"""Профили для уже существующих пользователей (в т.ч. администратора).

Знакомство им не навязывается (onboarding = dismissed): начать его можно со страницы профиля.
"""
from django.conf import settings
from django.db import migrations


def create_profiles(apps, schema_editor):
    User = apps.get_model(*settings.AUTH_USER_MODEL.split('.'))
    Profile = apps.get_model('profiles', 'Profile')
    existing = set(Profile.objects.values_list('user_id', flat=True))
    Profile.objects.bulk_create([Profile(user_id=pk, onboarding='dismissed')
                                 for pk in User.objects.values_list('pk', flat=True) if pk not in existing])


class Migration(migrations.Migration):

    dependencies = [
        ('profiles', '0001_initial'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunPython(create_profiles, migrations.RunPython.noop),
    ]
