"""Regression tests: same subject printed twice on the Term 1 2026 report."""
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from apps.classes.models import SchoolClass
from apps.students.models import Student
from apps.subjects.models import Subject
from apps.results.models import Result
from api.views.grades import (
    get_grade_and_remark, get_thresholds, round_half_up, dedupe_results_by_subject,
)

TERM, YEAR = "term1", 2026


class DuplicateSubjectTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_user(username="admin", password="x", is_staff=True, is_superuser=True)
        self.api = APIClient()
        self.api.force_authenticate(self.admin)

        self.b3 = SchoolClass.objects.create(name="Basic 3", level="basic_1_6")
        self.b4 = SchoolClass.objects.create(name="Basic 4", level="basic_1_6")
        self.m3 = Subject.objects.create(name="Mathematics", school_class=self.b3)
        self.m4 = Subject.objects.create(name="Mathematics", school_class=self.b4)
        self.e4 = Subject.objects.create(name="English", school_class=self.b4)

        u = User.objects.create_user(username="s1", password="x")
        # student was in Basic 3, has been promoted to Basic 4
        self.student = Student.objects.create(
            user=u, admission_number="A1", first_name="Ama", last_name="K", school_class=self.b4)

        # carried-forward baseline still on LAST class's subject + fresh entry on current subject
        self.stale = Result.objects.create(student=self.student, subject=self.m3, school_class=self.b4,
                                           term=TERM, year=YEAR, reopen=10, ca=20, exams=20)
        self.fresh = Result.objects.create(student=self.student, subject=self.m4, school_class=self.b4,
                                           term=TERM, year=YEAR, reopen=15, ca=30, exams=30)
        Result.objects.create(student=self.student, subject=self.e4, school_class=self.b4,
                              term=TERM, year=YEAR, reopen=10, ca=20, exams=20)

    def _report(self):
        r = self.api.get(f"/api/report/student/{self.student.id}/?term={TERM}&year={YEAR}")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_report_lists_each_subject_once_and_keeps_current_class_row(self):
        data = self._report()
        names = [s["subject"] for s in data["subjects"]]
        self.assertEqual(sorted(names), ["English", "Mathematics"])
        maths = next(s for s in data["subjects"] if s["subject"] == "Mathematics")
        self.assertEqual(maths["score"], 75)            # fresh row, not the 50 baseline
        self.assertEqual(data["total_score"], 125)      # 75 + 50, not 175
        self.assertEqual(data["average_score"], 63)     # 62.5 rounds half UP
        self.assertEqual(data["school_class"], "Basic 4")

    def test_pdf_still_builds(self):
        r = self.api.get(f"/api/report/student/{self.student.id}/pdf/?term={TERM}&year={YEAR}")
        self.assertEqual(r.status_code, 200)

    def test_bulk_save_rejects_other_class_subject(self):
        r = self.api.post("/api/results/bulk-save/", [{
            "student": self.student.id, "subject": self.m3.id, "term": TERM, "year": YEAR,
            "reopen": 5, "ca": 5, "exams": 5}], format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("belongs to", r.json()["errors"][0]["error"])

    def test_serializer_rejects_other_class_subject(self):
        r = self.api.post("/api/results/", {
            "student": self.student.id, "subject": self.m3.id, "term": "term2", "year": YEAR,
            "reopen": 5, "ca": 5, "exams": 5}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("subject", r.json())

    def test_repair_command_dry_run_then_apply(self):
        out = StringIO()
        call_command("audit_stray_result_classes", "--term", TERM, "--year", YEAR, stdout=out)
        self.assertIn("DUPLICATE", out.getvalue())
        self.assertEqual(Result.objects.filter(student=self.student).count(), 3)   # dry run wrote nothing
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):   # --apply without --backup is refused
            call_command("audit_stray_result_classes", "--term", TERM, "--year", YEAR, "--apply", stdout=StringIO())
        import tempfile, os, csv
        bk = os.path.join(tempfile.mkdtemp(), "bk.csv")
        call_command("audit_stray_result_classes", "--term", TERM, "--year", YEAR, "--apply", "--backup", bk, stdout=StringIO())
        with open(bk) as fh:
            saved = list(csv.DictReader(fh))
        self.assertIn(str(self.stale.pk), [r["id"] for r in saved if r["action"] == "deleted-duplicate"])
        self.assertEqual(Result.objects.filter(student=self.student).count(), 2)
        self.assertFalse(Result.objects.filter(pk=self.stale.pk).exists())
        self.assertTrue(Result.objects.filter(pk=self.fresh.pk).exists())

    def test_repair_repoints_single_wrong_class_row(self):
        self.stale.delete()
        self.fresh.delete()
        old = Result.objects.create(student=self.student, subject=self.m3, school_class=self.b4,
                                    term=TERM, year=YEAR, reopen=10, ca=20, exams=20)
        import tempfile, os
        bk = os.path.join(tempfile.mkdtemp(), "bk.csv")
        call_command("audit_stray_result_classes", "--term", TERM, "--year", YEAR, "--apply", "--backup", bk, stdout=StringIO())
        old.refresh_from_db()
        self.assertEqual(old.subject_id, self.m4.id)

    def test_grade_band_50_54_basic_1_6_is_E(self):
        self.assertEqual(get_grade_and_remark(52, get_thresholds("basic_1_6"))[0], "E")
        self.assertEqual(get_grade_and_remark(49, get_thresholds("basic_1_6"))[0], "E2")

    def test_round_half_up_and_normalised_dedupe(self):
        self.assertEqual(round_half_up(72.5), 73)
        self.assertEqual(round_half_up(62.4), 62)
        sp = Subject.objects.create(name=" mathematics ", school_class=self.b3)
        r = Result.objects.create(student=self.student, subject=sp, school_class=self.b4,
                                  term="term2", year=YEAR, reopen=1, ca=1, exams=1)
        self.assertEqual(len(dedupe_results_by_subject([r, r], self.b4.id)), 1)
