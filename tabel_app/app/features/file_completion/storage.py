from pathlib import Path
from ...core import db, storage
PACKAGE = str(Path(__file__).parent)

def load_rules():
    defaults = storage.load_resource_json("file_completion", PACKAGE, "rules.json")
    custom = db.feature_load("file_completion", "rules.json")
    if custom is not None:
        # Новые типы доступны после обновления, прежние пользовательские правки сохраняются.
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
    version = datetime.now().strftime("rules_%Y%m%d_%H%M%S_%f.json")
    db.feature_save_many("file_completion", {version: old, "rules.json": rules})
