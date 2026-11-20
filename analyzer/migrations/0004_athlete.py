"""Справочник спортсменов: текстовое поле Video.athlete → внешний ключ на Athlete."""
import django.db.models.deletion
from django.db import migrations, models


def names_to_athletes(apps, schema_editor):
    Athlete = apps.get_model('analyzer', 'Athlete')
    Video = apps.get_model('analyzer', 'Video')
    for video in Video.objects.all():
        name = ' '.join((video.athlete_name or '').split())
        if not name:
            continue
        athlete = Athlete.objects.filter(name__iexact=name).first() or Athlete.objects.create(name=name)
        video.athlete = athlete
        video.save(update_fields=['athlete'])


def athletes_to_names(apps, schema_editor):
    Video = apps.get_model('analyzer', 'Video')
    for video in Video.objects.exclude(athlete=None):
        video.athlete_name = video.athlete.name
        video.save(update_fields=['athlete_name'])


class Migration(migrations.Migration):

    dependencies = [
        ('analyzer', '0003_recognition_elements'),
    ]

    operations = [
        migrations.CreateModel(
            name='Athlete',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=200, unique=True, verbose_name='Name')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={'ordering': ['name'], 'verbose_name': 'Skater', 'verbose_name_plural': 'Skaters'},
        ),
        migrations.RenameField('video', 'athlete', 'athlete_name'),
        migrations.AddField(
            model_name='video',
            name='athlete',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name='videos', to='analyzer.athlete', verbose_name='Skater'),
        ),
        migrations.RunPython(names_to_athletes, athletes_to_names),
        migrations.RemoveField('video', 'athlete_name'),
    ]
