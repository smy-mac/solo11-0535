import re
from fractions import Fraction


class Invalid(ValueError):
    pass


class Blocked(Exception):
    def __init__(self, reason, details=None):
        super().__init__(reason)
        self.details = details


def fields(value, names):
    if not isinstance(value, dict) or value.keys() != set(names.split()):
        raise Invalid('INVALID_FIELDS')
    return value


def identifier(value):
    if not isinstance(value, str) or not value.strip():
        raise Invalid('INVALID_ID')
    return value


def number(value, low=0, high=10**9, integer=False):
    if type(value) is not int and not (isinstance(value, str) and re.fullmatch(
            r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+|[0-9]+/[0-9]+)', value)):
        raise Invalid('INVALID_NUMBER')
    try:
        result = Fraction(value)
    except (ValueError, ZeroDivisionError):
        raise Invalid('INVALID_NUMBER') from None
    if not low <= result <= high or result.denominator > (1 if integer else 10**6):
        raise Invalid('NUMBER_RANGE')
    return result.numerator if integer else result


def minute(value):
    return number(value, high=10**6, integer=True)


def encode(value):
    if isinstance(value, Fraction):
        return str(value)
    if isinstance(value, dict):
        return {key: encode(item) for key, item in value.items()}
    if isinstance(value, list):
        return [encode(item) for item in value]
    return value


def require(condition, reason):
    if not condition:
        raise Blocked(reason)


def config(raw, numeric, integers='', positive='', ratios=''):
    keys = numeric.split() + integers.split()
    fields(raw, 'id ' + ' '.join(keys))
    result = {'id': identifier(raw['id'])}
    for key in keys:
        result[key] = number(raw[key], high=1 if key in ratios.split() else 10**9,
                             integer=key in integers.split())
        if key in positive.split() and result[key] <= 0:
            raise Invalid('CONFIG_RANGE')
    return result
