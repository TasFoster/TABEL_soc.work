"""Склонение ФИО для подстановки в русскоязычные документы."""

import re

_VOWELS = "аеёиоуыэюя"
_SOFT = "жчшщц"


def _surname_case(word, female, case):
    if not word:
        return word
    low = word.casefold()
    instrumental = case == "instrumental"
    if low.endswith(("их", "ых")):
        return word
    if low.endswith(("ская", "цкая", "ая")):
        return word[:-2] + "ой"
    if low.endswith("яя"):
        return word[:-2] + "ей"
    if low.endswith(("ова", "ева", "ёва", "ина", "ына")):
        return word[:-1] + "ой"
    if low.endswith("а") and len(low) > 1 and low[-2] not in _VOWELS:
        if case == "genitive":
            return word[:-1] + ("и" if low[-2] in "гкхжчшщ" else "ы")
        if case == "dative":
            return word[:-1] + "е"
        return word[:-1] + ("ей" if low[-2] in _SOFT else "ой")
    if not female:
        if low.endswith(("ский", "цкий")):
            return word[:-2] + ("им" if instrumental else "ого")
        if low.endswith(("ый", "ой")):
            return word[:-2] + ("ым" if instrumental else "ого")
        if low.endswith(("ов", "ев", "ёв", "ин", "ын")):
            return word + ("ым" if instrumental else "а")
        if low.endswith(("й", "ь")):
            return word[:-1] + ("ем" if instrumental else "я")
        if low[-1] not in _VOWELS:
            return word + ("ом" if instrumental else "а")
    return word


def inflect_name(full_name, case="instrumental"):
    """Подставить падеж для ФИО из справочника, сохраняя сокращённые записи."""
    words = full_name.split()
    if len(words) != 3 or not all(word.replace("-", "").isalpha() for word in words):
        return full_name
    surname, name, patronymic = words
    female = patronymic.casefold().endswith(("вна", "чна", "шна"))
    if not female and not patronymic.casefold().endswith(("ич", "ыч")):
        return full_name
    instrumental = case == "instrumental"
    dative = case == "dative"
    surname = "-".join(_male_dative(part) if dative and not female else _surname_case(part, female, case)
                       for part in surname.split("-"))
    lower_name = name.casefold()
    if dative:
        if lower_name.endswith(("ия", "ья")):
            name = name[:-1] + ("и" if lower_name.endswith("ия") else "е")
        elif lower_name.endswith(("а", "я")):
            name = name[:-1] + "е"
        elif female and lower_name.endswith("ь"):
            name = name[:-1] + "и"
        elif lower_name == "лев":
            name = name[:1] + "ьву"
        elif lower_name == "павел":
            name = name[:1] + "авлу"
        elif not female and lower_name.endswith(("й", "ь")):
            name = name[:-1] + "ю"
        elif not female and lower_name[-1] not in _VOWELS:
            name += "у"
        patronymic = patronymic[:-1] + "е" if female else patronymic + "у"
        return " ".join((surname, name, patronymic))
    if lower_name.endswith("я"):
        name = name[:-1] + ("ей" if instrumental else "и")
    elif lower_name.endswith("а"):
        soft = lower_name[-2:-1] in _SOFT
        suffix = ("ей" if soft else "ой") if instrumental else (
            "и" if lower_name[-2:-1] in "гкхжчшщ" else "ы")
        name = name[:-1] + suffix
    elif female and lower_name.endswith("ь"):
        name = name + "ю" if instrumental else name[:-1] + "и"
    elif not female and lower_name.endswith(("й", "ь")):
        name = name[:-1] + ("ем" if instrumental else "я")
    elif not female and lower_name[-1] not in _VOWELS:
        name += "ом" if instrumental else "а"
    if female:
        patronymic = patronymic[:-1] + ("ой" if instrumental else "ы")
    else:
        patronymic += "ем" if instrumental else "а"
    return " ".join((surname, name, patronymic))


def manager_names(full_name):
    if not full_name:
        return "________________", "________________"
    initials_first = re.fullmatch(r"\s*((?:[А-ЯЁ]\.\s*){1,2})([А-ЯЁа-яё-]+)\s*", full_name)
    surname_first = re.fullmatch(r"\s*([А-ЯЁа-яё-]+)\s+((?:[А-ЯЁ]\.\s*){1,2})", full_name)
    female = True
    if initials_first:
        initials, surname = initials_first.groups()
    elif surname_first:
        surname, initials = surname_first.groups()
    else:
        words = full_name.split()
        surname = words[0]
        initials = "".join(w[:1] + "." for w in words[1:3])
        female = not (len(words) > 2 and words[2].endswith(("ич", "ыч")))
    initials = "".join(initials.split())
    # В шапке инициалы следуют за фамилией, в подписи — перед ней.
    dative = _surname_case(surname, female, "dative") if female else _male_dative(surname)
    return f"{dative} {initials}".rstrip(), f"{initials}{surname}"


def _male_dative(surname):
    low = surname.casefold()
    if low.endswith(("ский", "цкий", "ый", "ой")):
        return surname[:-2] + "ому"
    if low.endswith("ний"):
        return surname[:-2] + "ему"
    if low.endswith(("их", "ых")):
        return surname
    if low.endswith(("й", "ь")):
        return surname[:-1] + "ю"
    if low[-1] not in _VOWELS:
        return surname + "у"
    return _surname_case(surname, False, "dative")
