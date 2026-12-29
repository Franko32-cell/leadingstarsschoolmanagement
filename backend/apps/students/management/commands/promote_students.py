"""
Move students to their next class. Fees are not touched:
billing carries arrears forward automatically.
Run ONCE per academic year; running it again promotes everyone again.

    python manage.py promote_students --dry-run
    python manage.py promote_students
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.classes.models import SchoolClass
from apps.students.models import Student

CLASS_PROMOTION_MAP = {
    **{f"Basic {n}": f"Basic {n + 1}" for n in range(1, 9)},
    "Little Angels": "Big Angels",
    "Big Angels": "Little Stars",
    "Little Stars": "Big Stars",
    "Big Stars": "Jewels",
}


class Command(BaseCommand):
    help = "Promote students to their next class."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        classes = list(SchoolClass.objects.all())
        plan = []
        for student in Student.objects.select_related("school_class").filter(school_class__isnull=False):
            old = student.school_class
            new_name = CLASS_PROMOTION_MAP.get(old.name)
            if not new_name:
                continue
            matches = [c for c in classes if c.name == new_name]
            if len(matches) > 1:
                matches = [c for c in matches if (c.section or "") == (old.section or "")]
            if len(matches) != 1:
                raise CommandError(f"Cannot find one target class for {old}. Nothing changed.")
            plan.append((student, old, matches[0]))

        for student, old, new in plan:
            self.stdout.write(f"{student.full_name}: {old} -> {new}")

        if options["dry_run"]:
            self.stdout.write("Dry run: nothing written.")
            return

        with transaction.atomic():
            for student, old, new in plan:
                student.school_class = new
                student.save(update_fields=["school_class"])
        self.stdout.write(f"Promoted {len(plan)} student(s).")