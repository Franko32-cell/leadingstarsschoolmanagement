Copy the files in backend/ and frontend/ over the same paths in your project (the patch file shows every line changed).
No migrations. Afterwards, on the server:
  python manage.py audit_stray_result_classes --term term1 --year 2026          (dry run, writes nothing)
  python manage.py audit_stray_result_classes --term term1 --year 2026 --apply  (repair)
  python manage.py test apps.results.test_duplicate_subjects
