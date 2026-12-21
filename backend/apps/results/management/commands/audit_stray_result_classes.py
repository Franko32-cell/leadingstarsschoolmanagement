"""
Management command: audit_stray_result_classes

Finds (and optionally repairs) Result rows that make a report show the same
subject twice, or that sit on a subject from the wrong class.

Background: Subject rows are per-class, and Result is unique on
(student, subject, term, year). A student can therefore hold two results whose
subjects share a name — typically a carried-forward row that still points at
last class's subject, plus a fresh row entered on the current class's subject.

What it checks, per student, for the chosen term/year:
  1. DUPLICATE  - several results whose subject names match (case/space-insensitive).
                  Keeps the row on the student's CURRENT-class subject (then
                  the newest) and deletes the others.
  2. WRONG-CLASS - a single result on a subject from another class. Re-points it
                  to the same-named subject in the student's current class when
                  one exists and the student has no result for it yet.
  3. STALE SCORE - stored `score` != reopen + ca + exams. Re-saves the row.

A duplicate group is skipped (reported as REVIEW) when the row that would be
kept is empty (0 marks) but the one that would be deleted has marks — a human
should decide that one.

Safety:
  * Dry run by default - nothing is written.
  * --apply REQUIRES --backup FILE.csv: every row that is deleted or re-pointed
    is written to that CSV first (all fields), so it can be restored.
  * --skip-stale leaves stored scores alone (duplicates / wrong-class only).
  * Stale-score lines are hidden unless --show-stale is given (there can be
    hundreds); the total is always printed.

Usage:
    python manage.py audit_stray_result_classes --term term1 --year 2026
    python manage.py audit_stray_result_classes --term term1 --year 2026 --show-stale
    python manage.py audit_stray_result_classes --term term1 --year 2026 \\
        --apply --backup /tmp/results_backup.csv [--skip-stale]
"""
import csv
from collections import defaultdict

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.results.models import Result
from apps.subjects.models import Subject
from api.views.grades import normalize_subject_name, dedupe_results_by_subject


class Command(BaseCommand):
    help = "Report/repair duplicate-subject, wrong-class and stale-score Result rows."

    def add_arguments(self, parser):
        parser.add_argument("--term", default="term1", choices=["term1", "term2", "term3"])
        parser.add_argument("--year", type=int, default=2026)
        parser.add_argument("--apply", action="store_true", help="Write changes (default is a dry run).")
        parser.add_argument("--backup", help="CSV file to save every deleted/re-pointed row to (required with --apply).")
        parser.add_argument("--skip-stale", action="store_true", help="Do not re-save rows whose stored score is out of sync.")
        parser.add_argument("--show-stale", action="store_true", help="List every stale-score row (can be hundreds).")

    def handle(self, *args, **opts):
        term, year, apply_ = opts["term"], opts["year"], opts["apply"]
        tag = "" if apply_ else "[DRY RUN] "
        if apply_ and not opts["backup"]:
            raise CommandError("--apply requires --backup FILE.csv so deleted rows can be restored.")

        backup_rows = []

        def fmt(r):
            return (f"#{r.id} {r.subject} reopen={r.reopen:g} ca={r.ca:g} exams={r.exams:g} "
                    f"sum={round(r.reopen + r.ca + r.exams, 1):g} stored={r.score:g}")

        def snapshot(r, action):
            backup_rows.append({
                "action": action, "id": r.id, "student_id": r.student_id,
                "admission_number": r.student.admission_number, "student": str(r.student),
                "subject_id": r.subject_id, "subject": str(r.subject),
                "school_class_id": r.school_class_id, "term": r.term, "year": r.year,
                "reopen": r.reopen, "ca": r.ca, "exams": r.exams, "score": r.score,
                "breakdown": r.breakdown, "subject_position": r.subject_position,
                "created_at": r.created_at,
            })

        rows = list(
            Result.objects.filter(term=term, year=year)
            .select_related("student", "student__school_class", "subject", "subject__school_class")
            .order_by("id")
        )
        by_student = defaultdict(list)
        for r in rows:
            by_student[r.student_id].append(r)

        counts = {"duplicate": 0, "repointed": 0, "review": 0, "stale": 0, "deleted": 0}
        affected = set()   # (subject_id, class_id) pairs needing rank recompute

        with transaction.atomic():
            for sid, srows in by_student.items():
                student = srows[0].student
                cls_id = student.school_class_id

                groups = defaultdict(list)
                for r in srows:
                    groups[normalize_subject_name(r.subject.name)].append(r)

                for name, grp in groups.items():
                    if len(grp) > 1:
                        counts["duplicate"] += 1
                        keep = dedupe_results_by_subject(grp, cls_id)[0]
                        drop = [r for r in grp if r.id != keep.id]
                        desc = " | ".join(fmt(r) for r in grp)
                        if keep.score == 0 and any(d.score > 0 for d in drop):
                            counts["review"] += 1
                            self.stdout.write(self.style.WARNING(
                                f"{tag}REVIEW  {student} / {name}: kept row is empty -> {desc}"))
                            continue
                        self.stdout.write(
                            f"{tag}DUPLICATE {student} / {name}: keep #{keep.id}, "
                            f"drop {[d.id for d in drop]}  ({desc})")
                        if apply_:
                            for d in drop:
                                affected.add((d.subject_id, cls_id))
                                snapshot(d, "deleted-duplicate")
                                d.delete()
                                counts["deleted"] += 1
                            affected.add((keep.subject_id, cls_id))
                    else:
                        r = grp[0]
                        if cls_id and r.subject.school_class_id != cls_id:
                            target = next(
                                (sj for sj in Subject.objects.filter(school_class_id=cls_id)
                                 if normalize_subject_name(sj.name) == name),
                                None,
                            )
                            clash = target and Result.objects.filter(
                                student=student, subject=target, term=term, year=year
                            ).exists()
                            if target and not clash:
                                counts["repointed"] += 1
                                self.stdout.write(
                                    f"{tag}WRONG-CLASS {student} / {name}: "
                                    f"{r.subject} -> {target}")
                                if apply_:
                                    affected.add((r.subject_id, cls_id))
                                    snapshot(r, "repointed")
                                    r.subject = target
                                    r.school_class_id = cls_id
                                    r.save()
                                    affected.add((target.id, cls_id))
                            else:
                                self.stdout.write(self.style.WARNING(
                                    f"{tag}WRONG-CLASS {student} / {name}: on {r.subject} "
                                    f"but no free matching subject in {student.school_class}"))

                for r in srows:
                    if round(r.reopen + r.ca + r.exams, 1) != r.score:
                        counts["stale"] += 1
                        if opts["show_stale"]:
                            self.stdout.write(f"{tag}STALE-SCORE {student}: {fmt(r)}")
                        if apply_ and not opts["skip_stale"] and Result.objects.filter(pk=r.pk).exists():
                            snapshot(r, "score-resynced")
                            r.save()

            if apply_:
                with open(opts["backup"], "w", newline="") as fh:
                    cols = ["action", "id", "student_id", "admission_number", "student", "subject_id",
                            "subject", "school_class_id", "term", "year", "reopen", "ca", "exams",
                            "score", "breakdown", "subject_position", "created_at"]
                    w = csv.DictWriter(fh, fieldnames=cols)
                    w.writeheader()
                    w.writerows(backup_rows)
                self.stdout.write(f"Backup written: {opts['backup']} ({len(backup_rows)} rows)")
                from api.views.result_view import recompute_subject_positions
                for subject_id, class_id in affected:
                    recompute_subject_positions(subject_id, term, class_id, year)
            else:
                transaction.set_rollback(True)

        self.stdout.write(self.style.SUCCESS(
            f"{tag}duplicates={counts['duplicate']} (deleted rows={counts['deleted']}), "
            f"re-pointed={counts['repointed']}, needs review={counts['review']}, "
            f"stale scores={counts['stale']}"
        ))
