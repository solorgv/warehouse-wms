from .primitives import dec
from .errors import need


def positive(value):
    q = dec(value)
    need(q > 0, "Количество должно быть больше нуля")
    return q
