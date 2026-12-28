from django.db import migrations, models


def fill_year(apps, schema_editor):
    Fee = apps.get_model("fees", "Fee")
    for f in Fee.objects.all():
        early = f.term != "term1" and f.created_at.month >= 9
        f.year = f.created_at.year + (1 if early else 0)
        f.save(update_fields=["year"])


class Migration(migrations.Migration):
    dependencies = [("fees", "0005_alter_fee_id_alter_paymenttransaction_id")]
    operations = [
        migrations.AddField("fee", "year", models.PositiveSmallIntegerField(default=0)),
        migrations.RunPython(fill_year, migrations.RunPython.noop),
        migrations.AlterUniqueTogether("fee", {("student", "year", "term")}),
    ]
