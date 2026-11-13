"""Компилирует locale/*/LC_MESSAGES/django.po → django.mo без GNU gettext (через polib).

На Windows нет msgfmt, поэтому стандартный `compilemessages` не работает.
После правки .po-файлов:  python manage.py compile_translations
"""
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Скомпилировать .po → .mo (polib, без GNU gettext)'

    def handle(self, *args, **opts):
        try:
            import polib
        except ImportError as exc:
            raise CommandError('pip install polib') from exc
        n = 0
        for base in settings.LOCALE_PATHS:
            for po_path in sorted(Path(base).glob('*/LC_MESSAGES/*.po')):
                po = polib.pofile(str(po_path))
                po.save_as_mofile(str(po_path.with_suffix('.mo')))
                untranslated = len(po.untranslated_entries())
                note = f', без перевода: {untranslated}' if untranslated else ''
                self.stdout.write(f'{po_path.parent.parent.name}: {po.percent_translated()}%{note}')
                n += 1
        self.stdout.write(self.style.SUCCESS(f'Скомпилировано каталогов: {n}'))
