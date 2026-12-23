"""AT-07: начисления, посчитанные вручную по тарифу (FR-05, FR-07, BR-03, BR-04).

Тариф: первые 15 мин бесплатно, 500 KZT за начатый час, не больше 3000 KZT за сутки.
Суммы записаны числами, а не формулой: иначе тест повторил бы ошибку кода.
"""

from datetime import datetime, timedelta, timezone

import pytest

from src.models import AccessType, ParkingSession, Tariff
from src.modules.tariff import price_for_session

T0 = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)
CAPPED = Tariff(free_minutes=15, price_per_hour=500, daily_cap=3000)
NO_CAP = Tariff(free_minutes=15, price_per_hour=500, daily_cap=None)
NO_FREE = Tariff(free_minutes=0, price_per_hour=500, daily_cap=3000)

# (стоянка в минутах, сумма)
ORDINARY = [
    (0, 0),
    (14, 0),
    (15, 0),
    (15 + 1 / 60, 500),  # первая секунда после бесплатного периода
    (74, 500),
    (75, 500),
    (76, 1000),
    (135, 1000),
    (136, 1500),
    (315, 2500),
    (316, 3000),
    (376, 3000),  # седьмой час: действует суточный максимум
    (1440, 3000),
    (1455, 3000),  # ровно сутки после бесплатного периода
    (1456, 3500),
    (1516, 4000),
    (2895, 6000),
    (2896, 6500),
]


def _price(minutes, tariff=CAPPED, access=None, free_until_min=None):
    until = None if free_until_min is None else T0 + timedelta(minutes=free_until_min)
    parking = ParkingSession(
        plate_number="123ABC02", entry_time=T0, access_type=access, free_until=until
    )
    return price_for_session(parking, tariff, T0 + timedelta(minutes=minutes))


@pytest.mark.parametrize(("minutes", "expected"), ORDINARY)
def test_ordinary_car(minutes, expected):
    assert _price(minutes) == expected


@pytest.mark.parametrize(
    ("minutes", "tariff", "expected"),
    [
        (600, NO_CAP, 5000),
        (1455, NO_CAP, 12000),
        (60, NO_FREE, 500),
        (61, NO_FREE, 1000),
    ],
)
def test_other_tariffs(minutes, tariff, expected):
    assert _price(minutes, tariff) == expected


@pytest.mark.parametrize(
    ("minutes", "access", "free_until_min", "expected"),
    [
        (600, AccessType.GREEN, None, 0),
        (120, AccessType.YELLOW, 120, 0),
        (135, AccessType.YELLOW, 120, 0),  # после срока снова 15 бесплатных минут
        (136, AccessType.YELLOW, 120, 500),
        (76, AccessType.YELLOW, -60, 1000),  # пропуск истёк до въезда
    ],
)
def test_access_lists(minutes, access, free_until_min, expected):
    assert _price(minutes, access=access, free_until_min=free_until_min) == expected
