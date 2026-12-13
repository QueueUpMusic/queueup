from django.core.validators import RegexValidator
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('league', '0023_pushsubscription_expo_web_enabled_at')]

    operations = [
        migrations.CreateModel(
            name='MobileAppUpdate',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('platform', models.CharField(choices=[('ios', 'iOS'), ('android', 'Android')], max_length=8, unique=True)),
                ('enabled', models.BooleanField(default=False)),
                ('target_version', models.CharField(
                    help_text='Older versions will see the update prompt. Enable this after the update is available in the store.',
                    max_length=26,
                    validators=[RegexValidator(r'\A[0-9]{1,8}(?:\.[0-9]{1,8}){1,2}\Z', 'Enter a version like 1.4 or 1.4.0.')],
                )),
                ('message', models.CharField(blank=True, help_text='Leave blank to use the default update message.', max_length=300)),
            ],
        ),
    ]
