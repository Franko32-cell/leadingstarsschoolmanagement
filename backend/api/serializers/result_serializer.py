from rest_framework import serializers

from apps.results.models import Result
from api.views.grades import get_grade_and_remark, get_thresholds

BREAKDOWN_KEYS = {"rk", "ca", "ex"}


class ResultSerializer(serializers.ModelSerializer):
    student_name = serializers.SerializerMethodField()
    subject_name = serializers.SerializerMethodField()
    class_name   = serializers.SerializerMethodField()

    # Grade and remark are computed from score + the student's class level.
    # Exposing them here removes the duplicated grading logic in the frontend.
    grade  = serializers.SerializerMethodField()
    remark = serializers.SerializerMethodField()

    class Meta:
        model  = Result
        fields = [
            "id",
            "student",
            "student_name",
            "subject",
            "subject_name",
            "school_class",
            "class_name",
            "term",
            "year",
            "reopen",
            "ca",
            "exams",
            "breakdown",        # input marks behind reopen/ca/exams
            "score",            # computed in model.save(), read-only
            "grade",            # computed here from score + level
            "remark",           # computed here from score + level
            "subject_position",
            "created_at",
        ]
        read_only_fields = ["score", "subject_position", "created_at", "grade", "remark"]

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def validate_breakdown(self, value):
        if value is None:
            return None
        if not isinstance(value, dict):
            raise serializers.ValidationError("breakdown must be an object.")
        unknown = set(value) - BREAKDOWN_KEYS
        if unknown:
            raise serializers.ValidationError(f"Unknown keys: {sorted(unknown)}")
        for k, v in value.items():
            if v is not None and not isinstance(v, dict):
                raise serializers.ValidationError(f"'{k}' must be an object or null.")
        return value

    def validate(self, attrs):
        """
        A result's subject must belong to the student's CURRENT class.
        Subjects are per-class rows; saving a subject from another class
        creates a second, same-named row on the student's report.
        """
        student = attrs.get("student") or getattr(self.instance, "student", None)
        subject = attrs.get("subject") or getattr(self.instance, "subject", None)
        if (
            student is not None and subject is not None
            and student.school_class_id
            and subject.school_class_id != student.school_class_id
        ):
            raise serializers.ValidationError({
                "subject": (
                    f"'{subject.name}' belongs to {subject.school_class}, but "
                    f"{student.full_name} is in {student.school_class}. "
                    "Pick the subject from the student's own class."
                )
            })
        return attrs

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _thresholds(self, obj):
        level = (
            getattr(obj.student.school_class, "level", "basic_7_9")
            if obj.student and obj.student.school_class
            else "basic_7_9"
        )
        return get_thresholds(level)

    # ------------------------------------------------------------------
    # Field methods
    # ------------------------------------------------------------------

    def get_student_name(self, obj):
        return obj.student.full_name if obj.student else "-"

    def get_subject_name(self, obj):
        return obj.subject.name if obj.subject else "-"

    def get_class_name(self, obj):
        return obj.school_class.name if obj.school_class else "-"

    def get_grade(self, obj):
        grade, _ = get_grade_and_remark(obj.score or 0, self._thresholds(obj))
        return grade

    def get_remark(self, obj):
        _, remark = get_grade_and_remark(obj.score or 0, self._thresholds(obj))
        return remark