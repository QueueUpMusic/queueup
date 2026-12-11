from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('league', '0022_anonymousparticipant_and_more')]

    operations = [
        migrations.AddField(
            model_name='pushsubscription',
            name='expo_web_enabled_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
