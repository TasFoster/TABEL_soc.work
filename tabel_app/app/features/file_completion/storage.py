import json
from pathlib import Path
from ...core import storage
PACKAGE = str(Path(__file__).parent)

def load_rules():
    default_path = Path(storage.feature_resource_dir('file_completion', PACKAGE)) / 'data/rules.json'
    defaults = json.loads(default_path.read_text(encoding='utf-8'))
    path = Path(storage.feature_data_dir('file_completion')) / 'rules.json'
    if path.exists():
        # Новые типы доступны после обновления, прежние пользовательские правки сохраняются.
        custom = json.loads(path.read_text(encoding='utf-8'))
        for kind in ('additional', 'paid'):
            standard = defaults[kind][0]
            # Прежний результат теперь является одним из исходных вариантов.
            previous_after = standard['before'] if kind == 'additional' else standard['before_variants'][0]
            for rule in custom.get(kind, []):
                before_variants = [standard['before'], *standard['before_variants']]
                if (rule.get('before') in before_variants
                        and rule.get('after') == previous_after
                        and rule.get('count') == standard['count']):
                    variants = list(dict.fromkeys(
                        [*standard['before_variants'], *rule.get('before_variants', [])]))
                    rule.update(standard)
                    rule['before_variants'] = [variant for variant in variants
                                               if variant not in (rule['before'], rule['after'])]
        for kind in ('additional_act', 'additional', 'paid'):
            for rule in custom.get(kind, []):
                standard = defaults[kind][0]
                if rule.get('before') == standard['before']:
                    variants = rule.setdefault('before_variants', [])
                    for variant in standard.get('before_variants', []):
                        if variant != rule.get('after') and variant not in variants:
                            variants.append(variant)
        if 'additional' in custom:
            rows = custom['additional']
            for standard in defaults['additional']:
                identifier = standard.get('id')
                if identifier and not any(
                    rule.get('id') == identifier or rule.get('before') == standard['before']
                    for rule in rows
                ):
                    rows.append(standard)
        defaults.update(custom)
    return defaults


def save_rules(rules):
    from .service import validate_rules
    validate_rules(rules)
    old = load_rules()
    from datetime import datetime
    storage.save_json('file_completion', 'rules_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.json', old)
    storage.save_json('file_completion', 'rules.json', rules)
