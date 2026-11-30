"""Контроллер проверки, преобразования и очереди файлов."""
import difflib
import re
import zipfile
from pathlib import Path
from .names import recipient
from . import rtf
TYPES = {'additional':'Договоры на дополнительные услуги', 'free':'Договоры на бесплатные услуги',
         'paid':'Договоры на государственные услуги — платные',
         'additional_act':'Акты на государственные и дополнительные услуги',
         'additional_agreement':'Допсоглашения на дополнительные услуги'}
AGREEMENT_TITLE = re.compile(
    r'^Дополнительное\s+соглашение(?:[ \t]+№[^\n]+)?\s+'
    r'к\s+договору\s+о\s+предоставлении\s+дополнительных\s+социальных\s+услуг\b',
    re.I | re.M,
)


def validate_rules(rules):
    for key in TYPES:
        for rule in rules[key]:
            if not isinstance(rule.get('before_variants', []), list) or any(
                not isinstance(v,str) or not v.strip() for v in rule.get('before_variants', [])):
                raise ValueError('before_variants должен содержать непустые строки.')
            if 'previous_after' in rule and (
                not isinstance(rule['previous_after'], str) or not rule['previous_after'].strip()
            ):
                raise ValueError('previous_after должен содержать прежний текст дополнения.')
        rows = rules[key]
        if not rows or any(not isinstance(r.get('before'), str) or not r['before'].strip() or
                           not isinstance(r.get('after'), str) or not r['after'].strip() or
                           r['before'] == r['after'] or not isinstance(r.get('count'), int) or r['count']<1 for r in rows):
            raise ValueError('Укажите непустые разные before/after и положительное count для каждого типа.')


def locate(text, fragment):
    # Пробелы/переносы Word могут различаться, содержание должно совпадать.
    pattern = r'\s+'.join(re.escape(x) for x in fragment.split())
    return list(re.finditer(pattern, text))


def locate_before(text, rule):
    fragments = [rule['before']] + rule.get('before_variants', [])
    previous = locate(text, rule['previous_after']) if 'previous_after' in rule else []
    found = {m.span(): m for m in previous}
    for fragment in fragments:
        for match in locate(text, fragment):
            # В готовом договоре старый пункт оплаты может включать текст черновика.
            if not any(m.start() <= match.start() and match.end() <= m.end() for m in previous):
                found[match.span()] = match
    return [found[key] for key in sorted(found)]


def transform(raw, kind, rules):
    validate_rules(rules)
    parsed = rtf.parse(raw)
    text = parsed[0]
    if kind not in TYPES:
        raise ValueError('Неизвестный тип договора.')
    # Тип определяется заголовком внутри документа, а не именем файла.
    act = bool(re.search(r'Акт\s+сдачи[-–‑]при[её]мки\s+оказанных\s+'
                         r'(?:(?:государственных|дополнительных)\s+)?социальных\s+услуг'
                         r'|Акт\s+сдачи[-–‑]при[её]мки\s+оказанных\s+'
                         r'(?:государственных|дополнительных)\s+услуг', text, re.I))
    if act != (kind == 'additional_act'):
        raise ValueError('Тип документа не соответствует выбранному: акт или договор.')
    agreement = bool(AGREEMENT_TITLE.search(text))
    if agreement != (kind == 'additional_agreement'):
        raise ValueError('Тип документа не соответствует выбранному: дополнительное соглашение или другой документ.')
    additional = 'Договор о предоставлении дополнительных социальных услуг' in text
    if not act and not agreement and additional != (kind == 'additional'):
        raise ValueError('Тип договора не соответствует выбранному.')
    if kind in ('free','paid'):
        match = re.search(r'Стоимость\s+Услуг,\s+предусмотренных\s+настоящим\s+Договором,\s+составляет\s+([\d ,\.]+)', text)
        if not match:
            raise ValueError('Не найдена сумма договора для проверки типа.')
        zero = float(match[1].replace(' ','').replace(',','.')) == 0
        if zero != (kind == 'free'):
            raise ValueError('Сумма договора не соответствует выбранному типу.')
    draft_rules = []
    for rule in rules[kind]:
        before, after = locate_before(text,rule), locate(text,rule['after'])
        # after может содержать before (добавление предложения).
        covered = [b for b in before if not any(a.start()<=b.start() and b.end()<=a.end() for a in after)]
        if len(after)==rule['count'] and not covered:
            continue
        elif len(covered)==rule['count'] and not after:
            draft_rules.append(rule)
        else:
            raise ValueError('Неоднозначный или частично дополненный файл: проверьте текст и правила.')
    if not draft_rules:
        return raw, 'Уже готов — пропущен', ''
    # Оплата и блоки подписи в договорах на допуслуги могли быть заполнены
    # независимо. Для каждой строки по-прежнему требуется полное совпадение.
    if kind != 'additional' and len(draft_rules) != len(rules[kind]):
        payment = rules[kind][0]
        previous = payment.get('previous_after')
        # Готовый платный договор можно обновить, сохранив обе заполненные подписи.
        if not (kind == 'paid' and draft_rules == [payment] and previous
                and len(locate(text, previous)) == payment['count']):
            raise ValueError('Часть дополнений уже внесена. Требуется ручная проверка.')
    result = raw
    for rule in draft_rules:
        # При замене справа налево смещения слева остаются действительными.
        for m in reversed(locate_before(parsed[0], rule)):
            result = rtf.replace(result, m.start(), m.end(), rule['after'], parsed)
        parsed = rtf.parse(result)
    final = parsed[0]
    for rule in rules[kind]:
        if len(locate(final, rule['after'])) != rule['count']:
            raise ValueError('Не удалось проверить результат.')
    diff = '\n'.join(difflib.unified_diff(text.splitlines(),final.splitlines(),fromfile='Черновик',tofile='Результат',lineterm=''))
    return result, 'Готов к сохранению', diff


def read_inputs(paths):
    rows = []
    for path in paths:
        path = Path(path)
        try:
            if path.suffix.lower()=='.zip':
                with zipfile.ZipFile(path) as archive:
                    entries = [e for e in archive.infolist() if not e.is_dir()]
                    if len(entries)>2000 or sum(e.file_size for e in entries)>512_000_000:
                        raise ValueError('ZIP превышает 2000 файлов или 512 МБ.')
                    for entry in entries:
                        name = entry.filename
                        try:
                            if Path(name).suffix.lower()!='.rtf' or entry.file_size>32_000_000:
                                raise ValueError('Поддерживается только RTF до 32 МБ.')
                            rows.append({'name':path.name+' / '+name,'raw':archive.read(entry)})
                        except Exception as exc:
                            rows.append({'name':name,'error':str(exc)})
            else:
                if path.suffix.lower()!='.rtf' or path.stat().st_size>32_000_000:
                    raise ValueError('Поддерживается только RTF до 32 МБ.')
                rows.append({'name':path.name,'raw':path.read_bytes()})
        except Exception as exc:
            rows.append({'name':str(path),'error':str(exc)})
    return rows


def save_results(rows, destination, zipped=False):
    folder = Path(destination).parent if zipped else Path(destination)
    folder.mkdir(parents=True,exist_ok=True)
    outputs = {}
    for i,row in enumerate(rows,1):
        if row.get('result') is not None and row.get('changed'):
            # Плоские уникальные имена, без извлечения путей из ZIP.
            stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', Path(row['name'].split(' / ')[-1]).stem).rstrip('. ')[:120] or 'договор'
            text, _ = rtf.parse(row['result'])
            client = recipient(text)
            if AGREEMENT_TITLE.search(text):
                kind = 'допсоглашение'
            else:
                kind = 'акт' if re.search(r'^Акт сдачи', text, re.M | re.I) else 'договор'
            base = f'{client}_{kind}' if client else f'{i:03d}_{stem}_готовый'
            name = base + '.rtf'
            serial = 2
            while name in outputs:
                name = f'{base}_{serial}.rtf'
                serial += 1
            outputs[name] = row['result']
    if not outputs:
        raise ValueError('Нет новых результатов для сохранения.')
    if zipped:
        target = Path(destination)
        if target.exists():
            raise ValueError('Выберите новое имя ZIP, чтобы сохранить исходники.')
        with zipfile.ZipFile(target,'x',zipfile.ZIP_DEFLATED) as archive:
            for name,content in outputs.items(): archive.writestr(name,content)
    else:
        if any((folder/name).exists() for name in outputs):
            raise ValueError('В папке уже есть результаты с такими именами. Выберите пустую папку.')
        for name,content in outputs.items():
            with (folder/name).open('xb') as stream: stream.write(content)
    return len(outputs)
