"""Скоринг ISU: базовые стоимости, поправки за недокрут, GOE и сбавки.

Чистый Python, Django не нужен. Значения сверять с актуальными ISU Communications
(Scale of Values и GOE reductions) — менять только здесь и в knowledge.ERRORS.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

def _lazy(text):
    """gettext_lazy, если доступен Django (модуль используется и без него)."""
    try:
        from django.utils.translation import gettext_lazy
        return gettext_lazy(text)
    except Exception:  # pragma: no cover
        return text


JUMP_NAMES = {
    'T': _lazy('Toe loop'),
    'S': _lazy('Salchow'),
    'Lo': _lazy('Loop'),
    'F': _lazy('Flip'),
    'Lz': _lazy('Lutz'),
    'A': _lazy('Axel'),
}
REVOLUTION_NAMES = {1: _lazy('Single'), 2: _lazy('Double'), 3: _lazy('Triple'), 4: _lazy('Quad')}


def jump_label(code: str) -> str:
    """'3Lz' → '3Lz — Triple Lutz' на активном языке (порядок слов задаёт перевод)."""
    try:
        from django.utils.translation import gettext
        fmt = gettext('%(code)s — %(revolutions)s %(jump)s')
    except Exception:  # pragma: no cover
        fmt = '%(code)s — %(revolutions)s %(jump)s'
    n, kind = int(code[0]), code[1:]
    return fmt % {'code': code, 'revolutions': REVOLUTION_NAMES[n], 'jump': JUMP_NAMES[kind]}


def _lazy_label(code):
    try:
        from django.utils.functional import lazy
        return lazy(jump_label, str)(code)
    except Exception:  # pragma: no cover
        return code


# Scale of Values (одиночные прыжки) — по таблице заказчика (сальхов 3S=4.20, 4S=9.50).
# Флип в таблице заказчика не указан — значения по ISU SOV.
BASE_VALUES: dict[str, Decimal] = {
    code: Decimal(v)
    for code, v in {
        '1T': '0.40', '1S': '0.40', '1Lo': '0.50', '1F': '0.50', '1Lz': '0.60', '1A': '1.10',
        '2T': '1.30', '2S': '1.30', '2Lo': '1.70', '2F': '1.80', '2Lz': '2.10', '2A': '3.30',
        '3T': '4.20', '3S': '4.20', '3Lo': '4.90', '3F': '5.30', '3Lz': '5.90', '3A': '8.00',
        '4T': '9.50', '4S': '9.50', '4Lo': '10.50', '4F': '11.00', '4Lz': '11.50', '4A': '12.50',
    }.items()
}

# Подписи вычисляются лениво — на языке запроса
JUMP_CHOICES = [(code, _lazy_label(code)) for code in BASE_VALUES]

UNDERROTATED_FACTOR = Decimal('0.8')   # знак <
FALL_DEDUCTION = Decimal('-1.00')
GOE_STEP = Decimal('0.1')              # 1 шаг GOE = 10 % базовой стоимости
GOE_MIN, GOE_MAX = -5, 5


def split_code(code: str) -> tuple[int, str]:
    """'3Lz' → (3, 'Lz')."""
    return int(code[0]), code[1:]


def revolutions(code: str) -> float:
    """Фактическое число оборотов (у акселя на пол-оборота больше)."""
    n, kind = split_code(code)
    return n + 0.5 if kind == 'A' else float(n)


def lower_jump(code: str, by: int = 1) -> str | None:
    """Тот же прыжок с меньшим числом оборотов; None — если оборотов не осталось."""
    n, kind = split_code(code)
    n -= by
    return f'{n}{kind}' if n >= 1 else None


def q2(x: Decimal) -> Decimal:
    return x.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


@dataclass
class ProtocolLine:
    declared: str
    executed: str | None          # None — прыжок не выполнен
    marks: list[str] = field(default_factory=list)   # 'q', '<', '<<', 'F'
    base_value_declared: Decimal = Decimal('0')
    base_value: Decimal = Decimal('0')
    goe: int = 0
    goe_value: Decimal = Decimal('0')
    deductions: Decimal = Decimal('0')
    total: Decimal = Decimal('0')


def score_element(
    declared: str,
    executed: str | None,
    rotation_mark: str | None,
    goe_reductions: list[int],
    fall: bool,
) -> ProtocolLine:
    """Строка протокола.

    declared       — заявленный прыжок ('3Lz');
    executed       — фактически выполненный (после срыва может быть ниже), None — не выполнен;
    rotation_mark  — None | 'q' | '<' | '<<';
    goe_reductions — отрицательные шаги GOE от всех ошибок (включая недокрут);
    fall           — было ли падение (сбавка −1.00).
    """
    line = ProtocolLine(declared=declared or '', executed=executed,
                        base_value_declared=BASE_VALUES.get(declared, Decimal('0')))
    if executed is None:
        return line  # всё по нулям

    bv_code = executed
    if rotation_mark == '<<':
        bv_code = lower_jump(executed) or executed
    bv = BASE_VALUES[bv_code]
    if rotation_mark == '<':
        bv = bv * UNDERROTATED_FACTOR
    if rotation_mark:
        line.marks.append(rotation_mark)
    if fall:
        line.marks.append('F')

    goe = sum(goe_reductions)
    if fall:
        goe = GOE_MIN
    goe = max(GOE_MIN, min(GOE_MAX, goe))

    line.base_value = q2(bv)
    line.goe = goe
    line.goe_value = q2(line.base_value * GOE_STEP * goe)
    line.deductions = FALL_DEDUCTION if fall else Decimal('0')
    line.total = q2(line.base_value + line.goe_value + line.deductions)
    return line
