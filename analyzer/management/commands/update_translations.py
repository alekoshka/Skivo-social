"""Аналог makemessages + compilemessages без GNU gettext (на Windows его нет).

1. Извлекает строки из analyzer/**/*.py и profiles/**/*.py (_(), gettext, gettext_lazy) и шаблонов
   ({% translate %}, {% blocktranslate trimmed %}, _("...") в фильтрах).
2. Обновляет locale/<язык>/LC_MESSAGES/django.po: новые строки добавляются пустыми,
   готовые переводы сохраняются, исчезнувшие помечаются obsolete.
3. Компилирует .mo.

    python manage.py update_translations          # обновить и скомпилировать
    python manage.py update_translations --check  # только показать, чего не хватает (для CI)
"""
import ast
import re
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

FUNCS = {'_', 'gettext', 'gettext_lazy', '_lazy', 'gettext_noop'}
TR = re.compile(r'''\{%\s*(?:translate|trans)\s+(["'])(.*?)\1''')
FILTER = re.compile(r'''_\((["'])(.*?)\1\)''')
BLOCK = re.compile(r'\{%\s*blocktranslate([^%]*)%\}(.*?)\{%\s*endblocktranslate\s*%\}', re.S)
DIRS = {'zh-hans': 'zh_Hans'}
APPS = ['profiles']   # кроме analyzer


def extract(app_dir: Path) -> list[str]:
    ids: list[str] = []

    def add(s):
        if s and s not in ids:
            ids.append(s)

    for py in sorted(app_dir.rglob('*.py')):
        if 'migrations' in py.parts or py.name == 'tests.py':
            continue
        for node in ast.walk(ast.parse(py.read_text(encoding='utf-8'))):
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str):
                f = node.func
                name = f.id if isinstance(f, ast.Name) else getattr(f, 'attr', '')
                if name in FUNCS:
                    add(node.args[0].value)
    for tpl in sorted((app_dir / 'templates').rglob('*.html')):
        text = tpl.read_text(encoding='utf-8')
        for m in TR.finditer(text):
            add(m.group(2))
        for m in FILTER.finditer(text):
            add(m.group(2))
        for m in BLOCK.finditer(text):
            body = m.group(2)
            if 'trimmed' in m.group(1):
                body = ' '.join(ln.strip() for ln in body.strip().splitlines() if ln.strip())
            body = body.replace('%', '%%')
            add(re.sub(r'\{\{\s*(\w+)\s*\}\}', r'%(\1)s', body))
    return ids


class Command(BaseCommand):
    help = 'Обновить .po из исходников и скомпилировать .mo (без GNU gettext)'

    def add_arguments(self, parser):
        parser.add_argument('--check', action='store_true',
                            help='не менять файлы; код возврата 1, если есть непереведённое')

    def handle(self, *args, check=False, **opts):
        try:
            import polib
        except ImportError as exc:
            raise CommandError('pip install polib') from exc
        app_dir = Path(__file__).resolve().parents[2]
        ids = extract(app_dir)
        for extra in APPS:   # другие приложения проекта со строками интерфейса
            ids += [i for i in extract(app_dir.parent / extra) if i not in ids]
        locale = Path(settings.LOCALE_PATHS[0])
        problems = 0
        for code, _name in settings.LANGUAGES:
            if code == settings.LANGUAGE_CODE:
                continue  # исходные строки — английские
            po_path = locale / DIRS.get(code, code) / 'LC_MESSAGES' / 'django.po'
            po = polib.pofile(str(po_path)) if po_path.exists() else polib.POFile()
            if not po_path.exists():
                po.metadata = {'Language': code, 'Content-Type': 'text/plain; charset=UTF-8'}
            existing = {e.msgid: e for e in po}
            # строка снова используется, но в файле помечена устаревшей → её нет в .mo
            stale = [e.msgid for e in po if e.obsolete and e.msgid in ids]
            added = [i for i in ids if i not in existing]
            for msgid in added:
                po.append(polib.POEntry(msgid=msgid, msgstr=''))
            for entry in po:
                entry.obsolete = entry.msgid not in ids
            missing = [e.msgid for e in po if not e.obsolete and not e.msgstr]
            problems += len(missing) + (len(stale) if check else 0)
            if stale and check:
                self.stdout.write(f'{code}: устаревшие в .po, но используемые строки: {len(stale)} '
                                  '(запустите update_translations)')
            self.stdout.write(f'{code}: строк {len(ids)}, новых {len(added)}, без перевода {len(missing)}')
            if not check:
                po_path.parent.mkdir(parents=True, exist_ok=True)
                po.save(str(po_path))
                po.save_as_mofile(str(po_path.with_suffix('.mo')))
        if check and problems:
            raise CommandError(f'Непереведённых строк: {problems}')
        self.stdout.write(self.style.SUCCESS('Готово'))
