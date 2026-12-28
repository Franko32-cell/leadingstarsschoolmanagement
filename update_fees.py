"""Usage: python update_fees.py <backend_folder> [<frontend_folder>]
Updates your fee files in place (originals saved as *.bak) and writes the migration.
Nothing is written unless every edit matches."""
import os, re, sys

SKIP = {"node_modules", "venv", ".venv", "env", ".git", "migrations", "dist", "build", "site-packages"}

def find(marker):
    hits = set()
    for root in sys.argv[1:] or ["."]:
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if x not in SKIP]
            for f in files:
                p = os.path.realpath(os.path.join(d, f))
                if f.endswith((".py", ".js", ".jsx", ".tsx")) and f != "update_fees.py":
                    if marker in open(p, encoding="utf-8", errors="ignore").read():
                        hits.add(p)
    if len(hits) != 1:
        sys.exit(f"STOPPED: expected one file containing '{marker}', found {sorted(hits)}")
    return hits.pop()

def edit(text, old, new, count=1):
    pattern = r"\s*".join(map(re.escape, re.findall(r"\w+|[^\w\s]", old)))
    found = len(re.findall(pattern, text))
    if found != count:
        sys.exit(f"STOPPED (nothing changed): expected {count} of '{old}', found {found}")
    return re.sub(pattern, lambda m: new, text)

paths = {
    "models": find("class PaymentTransaction(models.Model)"),
    "views": find("def paystack_webhook"),
    "pdf": find("class ClassFeeBillPDFView"),
    "serializer": find("class FeeSerializer("),
}
# The frontend may live in another repository
has_react = any(
    f.endswith((".js", ".jsx", ".tsx")) and "const Fees = ()" in open(os.path.join(d, f), encoding="utf-8", errors="ignore").read()
    for root in sys.argv[1:] or ["."] for d, dirs, files in os.walk(root) if "node_modules" not in d for f in files
)
if has_react:
    paths["react"] = find("const Fees = ()")
src = {k: open(p, encoding="utf-8").read() for k, p in paths.items()}
if "def previous_balance" in src["models"]:
    sys.exit("Already updated.")

# ---- models
t = "from decimal import Decimal\n" + src["models"]
t = edit(t, 'amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)',
         'year          = models.PositiveSmallIntegerField(default=0)  # calendar year of the term\n'
         '    amount        = models.DecimalField(max_digits=10, decimal_places=2, default=0)')
t = edit(t, 'unique_together = ["student", "term"]', 'unique_together = ["student", "year", "term"]')
t = edit(t, '@property def total_amount', '''@staticmethod
    def period(year, term):
        # Order: Term 1 2026, then Term 2 2027, then Term 3 2027
        year = int(year)
        return (year if term == "term1" else year - 1, int(term[-1]))

    @property
    def key(self):
        return self.period(self.year, self.term)

    @property
    def total_amount''')
t = edit(t, 'class PaymentTransaction(', '''def previous_balance(student, year, term):
    target = Fee.period(year, term)
    earlier = [f for f in Fee.objects.filter(student=student) if f.key < target]
    if not earlier:
        return Decimal("0")
    # Latest earlier record only: its balance already includes older arrears
    return max(max(earlier, key=lambda f: f.key).balance, Decimal("0"))


def latest_fee(student_id):
    return max(Fee.objects.filter(student_id=student_id), key=lambda f: f.key)


class PaymentTransaction(''')
src["models"] = t

# ---- views
t = src["views"]
t = edit(t, 'from apps.fees.models import Fee, PaymentTransaction',
         'from apps.fees.models import Fee, PaymentTransaction, previous_balance, latest_fee')
t = edit(t, '# Cap amount at current balance', '''fee = latest_fee(fee.student_id)  # old debt lives on the latest bill

    # Cap amount at current balance''')
t = edit(t, 'fee = self.get_object() amount = request.data.get("amount")', '''fee = self.get_object()
        if latest_fee(fee.student_id).pk != fee.pk:
            return Response(
                {"error": "This balance was carried forward. Pay on the latest term."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        amount = request.data.get("amount")''')
t = edit(t, 'if term: qs = qs.filter(term=term)', '''if term:         qs = qs.filter(term=term)
        if params.get("year"): qs = qs.filter(year=params["year"])''')
t = edit(t, 'all([student_id, term, amount])', 'all([student_id, term, amount, request.data.get("year")])')
t = edit(t, 'all([school_class, term, amount])', 'all([school_class, term, amount, request.data.get("year")])')
t = edit(t, 'student=student, term=term, defaults={', '''student=student,
            term=term,
            year=request.data.get("year"),
            defaults={''', 2)
t = edit(t, '"arrears": to_decimal(request.data.get("arrears")),',
         '"arrears":       to_decimal(request.data.get("arrears"), previous_balance(student, request.data.get("year"), term)),')
t = edit(t, '"workbook_fee": workbook_fee, "paid": Decimal("0"),', '''"workbook_fee":  workbook_fee,
                    "arrears":       previous_balance(student, request.data.get("year"), term),
                    "paid":          Decimal("0"),''')
t = edit(t, 'fees = Fee.objects.filter( student__school_class_id=school_class, term=term, ).select_related', '''fees = Fee.objects.filter(
            student__school_class_id=school_class,
            term=term,
            year=request.query_params.get("year"),
        ).select_related''')
t = edit(t, 'created_at__year=year', 'year=year', 2)
t = edit(t, '"year": t.created_at.year', '"year":              fee.year')
src["views"] = t

# ---- PDF bills
t = src["pdf"]
t = edit(t, 'term = request.query_params.get("term")', '''term = request.query_params.get("term")
        year = request.query_params.get("year") or timezone.now().year''', 2)
t = edit(t, 'filter(student=student, term=term)', 'filter(student=student, term=term, year=year)')
t = edit(t, 'filter(student__school_class_id=school_class, term=term)',
         'filter(student__school_class_id=school_class, term=term, year=year)')
t, n = re.subn(r"\n[ \t]*year\s*=\s*getattr\([^\n]*", "", t)
if n != 2:
    sys.exit("STOPPED: PDF year lines not found")
src["pdf"] = t

# ---- serializer
src["serializer"] = edit(src["serializer"], '"term", "amount",', '"term",\n            "year",\n            "amount",')

# ---- React
if has_react:
    t = src["react"]
    t = edit(t, 'const YEARS = [2026,', 'const YEARS = [2027, 2026,')
    t = edit(t, 'useState("term1")', 'useState("term2")')
    t = edit(t, 'arrears: studentAssign.arrears || 0', 'arrears: studentAssign.arrears || undefined')
    t = edit(t, 'r.data.transactions || []', 'r.data || []')
    src["react"] = t

# ---- migration
mig = os.path.join(os.path.dirname(paths["models"]), "migrations")
names = [f[:-3] for f in os.listdir(mig) if re.match(r"\d{4}_.*\.py$", f)]
body = "".join(open(os.path.join(mig, n + ".py"), encoding="utf-8").read() for n in names)
leaf = [n for n in names if not re.search(rf"""['"]{n}['"]""", body)]
if len(leaf) != 1:
    sys.exit(f"STOPPED: could not pick the latest migration: {leaf}")
num = int(leaf[0][:4]) + 1
migration = f'''from django.db import migrations, models


def fill_year(apps, schema_editor):
    Fee = apps.get_model("fees", "Fee")
    for f in Fee.objects.all():
        early = f.term != "term1" and f.created_at.month >= 9
        f.year = f.created_at.year + (1 if early else 0)
        f.save(update_fields=["year"])


class Migration(migrations.Migration):
    dependencies = [("fees", "{leaf[0]}")]
    operations = [
        migrations.AddField("fee", "year", models.PositiveSmallIntegerField(default=0)),
        migrations.RunPython(fill_year, migrations.RunPython.noop),
        migrations.AlterUniqueTogether("fee", {{("student", "year", "term")}}),
    ]
'''

for k, p in paths.items():
    os.replace(p, p + ".bak")
    open(p, "w", encoding="utf-8").write(src[k])
    print("updated", p)
open(os.path.join(mig, f"{num:04d}_fee_year.py"), "w", encoding="utf-8").write(migration)
print(f"created migration {num:04d}_fee_year.py. Now run: python manage.py migrate")
