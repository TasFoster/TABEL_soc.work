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
        rows = rules[key]
        if not rows or any(not isinstance(r.get('before'), str) or not r['before'].strip() or
                           not isinstance(r.get('after'), str) or not r['after'].strip() or
                           r['before'] == r['after'] or not isinstance(r.get('count'), int) or r['count']<1 for r in rows):
            raise ValueError('Укажите непустые разные before/after и положительное count для каждого типа.')
        for rule in rows:
            maximum = rule.get('max_count', rule['count'])
            if not isinstance(maximum, int) or maximum < rule['count']:
                raise ValueError('max_count должен быть целым числом не меньше count.')


def locate(text, fragment):
    # Пробелы/переносы Word могут различаться, содержание должно совпадать.
    pattern = r'\s+'.join(re.escape(x) for x in fragment.split())
    return list(re.finditer(pattern, text))


def locate_before(text, rule, after):
    fragments = [rule['before']] + rule.get('before_variants', [])
    found = {(m.start(),m.end()):m for fragment in fragments for m in locate(text,fragment)}
    # Более короткий вариант может входить в старый или уже готовый пункт.
    ready = {match.span() for match in after}
    enclosing = found.keys() | ready
    return [found[start, end] for start, end in sorted(found)
            if (start, end) not in ready
            and not any(left <= start and end <= right and (left, right) != (start, end)
                        for left, right in enclosing)]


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
    expected_counts = []
    for rule in rules[kind]:
        after = locate(text, rule['after'])
        before = locate_before(text, rule, after)
        count = len(before) + len(after)
        if (not rule['count'] <= count <= rule.get('max_count', rule['count'])
                or (before and after and rule.get('id') != 'contract_payment')):
            raise ValueError('Неоднозначный или частично дополненный файл: проверьте текст и правила.')
        expected_counts.append(count)
        if before:
            draft_rules.append(rule)
    if not draft_rules:
        return raw, 'Уже готов — пропущен', ''
    # Условия оплаты могут обновляться в подписанных экземплярах.
    payment_only = kind == 'paid' and all(
        rule.get('id') == 'contract_payment' for rule in draft_rules)
    if kind != 'additional' and not payment_only and len(draft_rules) != len(rules[kind]):
        raise ValueError('Часть дополнений уже внесена. Требуется ручная проверка.')
    result = raw
    for rule in draft_rules:
        # При замене справа налево смещения слева остаются действительными.
        after = locate(parsed[0], rule['after'])
        for m in reversed(locate_before(parsed[0], rule, after)):
            result = rtf.replace(result, m.start(), m.end(), rule['after'], parsed)
        parsed = rtf.parse(result)
    final = parsed[0]
    for rule, count in zip(rules[kind], expected_counts):
        if len(locate(final, rule['after'])) != count:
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


def save_results(rows, destination, zipped=False, *, on_saved=None):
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
    if on_saved:
        on_saved(outputs)
    return len(outputs)
