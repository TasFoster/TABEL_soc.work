"""Запуск приложения (главное меню функций).

Двойной клик по собранному .exe или `python main.py` из исходников.
Функции находятся в app/features/<имя>; список — в app/features/registry.py.
"""

import os
import sys

# Чтобы импорт пакета app работал и из исходников, и из .exe.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

def _base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


_MUTEX = None


def _create_app_mutex():
    """Именованный мьютекс, чтобы установщик (Inno AppMutex) видел запущенную программу
    и предложил закрыть её перед обновлением. Не мешает работе при ошибке."""
    global _MUTEX
    try:
        import ctypes
        _MUTEX = ctypes.windll.kernel32.CreateMutexW(None, False, "TabelAppRunningMutex")
    except Exception:  # noqa: BLE001
        _MUTEX = None


def _selftest():
    """Скрытая самопроверка: формирует тестовый табель и пишет результат в файл.

    Нужна, чтобы проверить работу из собранного .exe (в оконном режиме нет консоли)."""
    import datetime
    import traceback

    base = _base_dir()
    log = os.path.join(base, "selftest_result.txt")
    try:
        from app.features.timesheet import storage
        from app.features.timesheet.service import generate_timesheet

        deps = storage.load_departments()
        dept = deps["departments"][0]
        today = datetime.date.today()
        out = os.path.join(base, "selftest_output.xls")
        generate_timesheet(dept, today.year, today.month, {}, out)
        with open(log, "w", encoding="utf-8") as f:
            f.write("OK " + out)
    except Exception:
        with open(log, "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())


def _selftest_reestr():
    """Самопроверка функции «Реестр»: формирует .ods из папки с тремя файлами.
    Папка передаётся следующим аргументом после --selftest-reestr."""
    import traceback

    base = _base_dir()
    log = os.path.join(base, "selftest_reestr_result.txt")
    try:
        idx = sys.argv.index("--selftest-reestr")
        folder = sys.argv[idx + 1]
        from app.features.reestr import gui as rgui, service

        found = rgui._detect(folder)
        prep = service.prepare(found["gos"], found["dop"], found["ipsu"])
        out = os.path.join(base, "selftest_reestr.ods")
        service.generate(prep, dept_number="9", zav_fio="Т.И.Шершнева", out_path=out)
        with open(log, "w", encoding="utf-8") as f:
            f.write("OK " + out)
    except Exception:
        with open(log, "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())


def _selftest_pril():
    """Самопроверка функции «Приложение к табелю»: засев БД + формирование .xls."""
    import datetime
    import traceback

    base = _base_dir()
    log = os.path.join(base, "selftest_pril_result.txt")
    try:
        from app.features.prilozhenie import service, storage

        storage.ensure_ready()
        depts = storage.list_departments()
        dept_id = depts[0]["id"]
        today = datetime.date.today()
        out = os.path.join(base, "selftest_pril.xls")
        _, res = service.generate_prilozhenie(dept_id, today.year, today.month, out)
        with open(log, "w", encoding="utf-8") as f:
            f.write(f"OK {out}\nИтого город={res['grand_total']['gor']} "
                    f"частный={res['grand_total']['chast']}")
    except Exception:
        with open(log, "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())


def _selftest_proezd():
    """Самопроверка «Проезд»: поездки из шаблона-образца -> .ods и .xlsx."""
    import traceback

    import datetime

    base = _base_dir()
    log = os.path.join(base, "selftest_proezd_result.txt")
    try:
        from app.features.proezd import service, storage

        tpl = storage.template_path()
        prepared = service.prepare(tpl)
        hdr = prepared["header"]
        s = storage.load_settings()
        today = datetime.date.today()
        month = service._month_index(hdr.get("month_upper", ""), s) or today.month
        ys = str(hdr.get("year", "")).strip()
        year = int(ys) if ys.isdigit() else today.year
        rows, note = service.build_rows(prepared, year, month, s)
        outputs = [os.path.join(base, f"selftest_proezd.{ext}") for ext in ("ods", "xlsx")]
        for out in outputs:
            service.generate(rows, hdr, year, month, out)
        total = sum(r["price"] for r in rows)
        with open(log, "w", encoding="utf-8") as f:
            f.write(f"OK {', '.join(outputs)}\nПоездок={len(rows)} сумма={total} "
                    f"OCR={'есть' if prepared['ocr_available'] else 'нет'}\n{note}")
    except Exception:
        with open(log, "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())


def _selftest_uslugi():
    """Самопроверка «Услуги-Деньги»: из папки с отчётом 071 и xlsx льготников -> .xlsx.
    Папка передаётся следующим аргументом после --selftest-uslugi."""
    import traceback

    base = _base_dir()
    log = os.path.join(base, "selftest_uslugi_result.txt")
    try:
        idx = sys.argv.index("--selftest-uslugi")
        folder = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else "."
        from app.features.uslugi_dengi import service

        f071 = fben = None
        for fn in os.listdir(folder):
            p = os.path.join(folder, fn)
            low = fn.lower()
            if low.endswith(".xls") and "071" in low:
                f071 = p
            elif (low.endswith(".xlsx") or low.endswith(".xls")) and (
                    "бесплат" in low or "частич" in low):
                fben = p
        data = service.prepare(f071, fben)
        out = os.path.join(base, "selftest_uslugi.xlsx")
        service.generate(data, out, 2, 2026, "9")
        with open(log, "w", encoding="utf-8") as f:
            f.write(f"OK {out}\nуслуг071={len(data['counts071'])} "
                    f"бесплатников={len(data['free_clients'])} "
                    f"частичников={len(data['part_cnt_clients'])}")
    except Exception:
        with open(log, "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())


def _selftest_gos():
    """Самопроверка «Отчёт по госзаданию»: из файла-источника -> .ods.
    Путь к файлу передаётся следующим аргументом после --selftest-gos."""
    import traceback

    base = _base_dir()
    log = os.path.join(base, "selftest_gos_result.txt")
    try:
        idx = sys.argv.index("--selftest-gos")
        src = sys.argv[idx + 1]
        from app.features.gos_zadanie import service

        data = service.prepare(src)
        out = os.path.join(base, "selftest_gos.ods")
        service.generate(data, out)
        with open(log, "w", encoding="utf-8") as f:
            f.write(f"OK {out}\nполучателей={len(data['clients'])} "
                    f"основных={len(data['main_services'])} доп={len(data['dop_services'])} "
                    f"новых_услуг={len(data['new_services'])}")
    except Exception:
        with open(log, "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())


def _selftest_pk():
    """Самопроверка «Проверка качества»: реестр .xls -> .ods (все четверги месяца).
    Путь к реестру передаётся следующим аргументом после --selftest-pk."""
    import datetime
    import traceback

    base = _base_dir()
    log = os.path.join(base, "selftest_pk_result.txt")
    try:
        idx = sys.argv.index("--selftest-pk")
        src = sys.argv[idx + 1]
        from app.features.proverka_kachestva import service

        wc = service.parse_workers_clients(src)
        if not wc["order"]:
            raise RuntimeError("в реестре не найдено ни одного соцработника")
        today = datetime.date.today()
        thus = service.month_thursdays(today.year, today.month)
        rows = []
        for worker in wc["order"][:3]:
            for j, (client, addr) in enumerate(wc["by_worker"][worker][:3]):
                d = thus[j % len(thus)] if thus else today
                rows.append({"date": service.format_date(d), "worker": worker,
                             "client": client, "address": addr, "phone": "", "result": "нет"})
        ctx = {"title": service.default_title("9"),
               "sign": service.default_sign("9", "Шершнева Т.И."),
               "dept_no": "9", "zav": "Шершнева Т.И."}
        out = os.path.join(base, "selftest_pk.ods")
        service.generate(out, ctx, rows)
        with open(log, "w", encoding="utf-8") as f:
            f.write(f"OK {out}\nсоцработников={len(wc['order'])} "
                    f"строк={len(rows)} четвергов={len(thus)}")
    except Exception:
        with open(log, "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())


def _selftest_peresmotr():
    """Самопроверка «Пересмотр»: отчёт ИПСУ -> список с окончанием срока -> .ods.
    Путь к отчёту ИПСУ передаётся следующим аргументом после --selftest-peresmotr."""
    import traceback

    base = _base_dir()
    log = os.path.join(base, "selftest_peresmotr_result.txt")
    try:
        idx = sys.argv.index("--selftest-peresmotr")
        src = sys.argv[idx + 1]
        from app.features.peresmotr import service

        # период — из последней даты окончания в отчёте (чтобы точно что-то нашлось)
        recs = service.reestr_parser.parse_ipsu(src)
        ends = [service.end_date(r.srok) for r in recs]
        ends = [e for e in ends if e]
        y, m = (ends[0].year, ends[0].month) if ends else (2026, 5)
        rows = service.find_expiring(src, y, m)
        ctx = {"title": service.default_title(y, m)}
        out = os.path.join(base, "selftest_peresmotr.ods")
        service.generate(out, ctx, rows)
        with open(log, "w", encoding="utf-8") as f:
            f.write(f"OK {out}\nпериод={m:02d}.{y} записей={len(rows)} всего_ИПСУ={len(recs)}")
    except Exception:
        with open(log, "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())


def _selftest_reestr_oplata():
    """Самопроверка «Реестр по оплате»: реестр .ods + журнал .xls -> правка -> .ods.
    Аргументы после --selftest-reestr-oplata: <реестр.ods> <журнал.xls>."""
    import traceback

    base = _base_dir()
    log = os.path.join(base, "selftest_reestr_oplata_result.txt")
    try:
        idx = sys.argv.index("--selftest-reestr-oplata")
        ods_src, jrn_src = sys.argv[idx + 1], sys.argv[idx + 2]
        from app.features.reestr_oplata import service, ods_editor as ed

        model, journal, plan = service.analyze(ods_src, jrn_src)
        # новым клиентам назначаем первого соцработника (для самопроверки)
        if model.gos_blocks:
            for ch in plan.by_category(service.CAT_NEW):
                ch.worker = model.gos_blocks[0].worker_fio
        service.apply_plan(model, plan, journal)
        out = os.path.join(base, "selftest_reestr_oplata.ods")
        ed.save(model, out)
        with open(log, "w", encoding="utf-8") as f:
            f.write(f"OK {out}\nпериод={journal['period']} блоков={len(model.gos_blocks)} "
                    f"изменений={len(plan.changes)} применено={len(plan.selected)}")
    except Exception:
        with open(log, "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())


def _selftest_plany():
    """Самопроверка «Планы»: шаблон месяца -> сдвиг года + соцработник -> .odt.
    Необязательные аргументы после --selftest-plany: <отд> <месяц> <год>."""
    import traceback

    base = _base_dir()
    log = os.path.join(base, "selftest_plany_result.txt")
    try:
        idx = sys.argv.index("--selftest-plany")
        args = sys.argv[idx + 1:idx + 4]
        dept = args[0] if len(args) >= 1 else "9"
        month = int(args[1]) if len(args) >= 2 else 1
        year = int(args[2]) if len(args) >= 3 else 2027
        from app.features.plany import service, storage

        out = os.path.join(base, "selftest_plany.odt")
        service.generate(out, dept, month, year)
        plan = service.build_plan(dept, month, year)
        nrows = sum(len(s["rows"]) for s in plan["sections"])
        # быстрая проверка всех 12 месяцев обоих отделений (без записи)
        bad = []
        for d in storage.departments():
            for m in range(1, 13):
                try:
                    p = service.build_plan(d, m, year)
                    if not p["sections"]:
                        bad.append("отд%s м%d пусто" % (d, m))
                except Exception as e:  # noqa: BLE001
                    bad.append("отд%s м%d: %s" % (d, m, e))
        with open(log, "w", encoding="utf-8") as f:
            f.write("OK %s\nотд=%s месяц=%d год=%d разделов=%d строк=%d соцработник=%r\n"
                    % (out, dept, month, year, len(plan["sections"]), nrows,
                       service.effective_worker(dept, year, month)))
            f.write("проблемные месяцы: %s" % (bad or "нет"))
    except Exception:
        with open(log, "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())


def _selftest_ocr():
    """Диагностика: доступен ли офлайн-OCR (winrt + cv2) в этой сборке (для .exe)."""
    base = _base_dir()
    log = os.path.join(base, "selftest_ocr_result.txt")
    try:
        from app.features.proezd import parser
        ok = parser.ocr_available()
        with open(log, "w", encoding="utf-8") as f:
            f.write(f"OCR_AVAILABLE={ok}")
    except Exception:
        import traceback
        with open(log, "w", encoding="utf-8") as f:
            f.write(traceback.format_exc())


def _selftest_release():
    """Проверка сборки и, с --selftest-desktop на Linux, окна и базы."""
    import json
    import traceback
    from app.core import storage

    result = {"ok": False}
    try:
        from app import shell
        from app.core import updater, version
        from app.features.registry import get_features
        variant, expected_version = sys.argv[-2:]
        features = get_features()
        expected = 15 if variant == "full" else 14
        keys = [feature.key for feature in features]
        required = {"protokol", "file_completion", "smart_edit", "explanatory_note", "leave_memo"}
        if (len(features) != expected or not required.issubset(keys)
                or (("proezd" in keys) != (variant == "full"))):
            raise RuntimeError(f"Unexpected features: {keys}")
        if version.APP_VERSION != expected_version or updater.variant_key() != variant:
            raise RuntimeError(f"Expected {variant} {expected_version}, "
                               f"got {updater.variant_key()} {version.APP_VERSION}")
        if variant == "full":
            from app.features.proezd import parser
            if not parser.ocr_available():
                raise RuntimeError("OCR dependencies missing in full build")
            if sys.platform == "linux":
                import cv2
                import numpy as np

                image = np.full((100, 500), 255, dtype=np.uint8)
                cv2.putText(image, "123456", (20, 72), cv2.FONT_HERSHEY_SIMPLEX, 2, 0, 3)
                ok, png = cv2.imencode(".png", image)
                if not ok or "123456" not in parser._tesseract_read(parser._tesseract(), png.tobytes()):
                    raise RuntimeError("Tesseract did not recognise the smoke image")
            else:
                from winrt.windows.graphics.imaging import BitmapDecoder
                from winrt.windows.storage import StorageFile
        # Проверяем новый ресурс и генерацию в обеих frozen-сборках, без БД.
        import tempfile
        import xlrd
        from app.features.timesheet import storage as ts_storage, excel_writer
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "timesheet.xls")
            excel_writer.generate(ts_storage.template_path(), out, {
                "employees": [{"n": 1, "fio": "Test", "marks": {1: 8},
                               "worked_days": 1, "worked_hours": 8}], "ndays": 30})
            book = xlrd.open_workbook(out)
            try:
                sheet = book.sheet_by_index(0)
                if sheet.cell_value(4, 38) != "0504421" or sheet.cell_value(15, 40) != 8:
                    raise RuntimeError("Wrong timesheet form or totals")
            finally:
                book.release_resources()
            from odf.opendocument import load
            from odf.teletype import extractText
            from odf.text import P
            from app.features.file_completion import storage as completion_storage, service as completion_service, rtf
            rules = completion_storage.load_rules()
            completion_service.validate_rules(rules)
            sample_text = 'Договор о предоставлении дополнительных социальных услуг\n'
            sample_text += ''.join(
                (rule['before'] + '\n') * rule['count'] for rule in rules['additional']
            )
            sample = ('{\\rtf1\\ansi\\uc1 ' + rtf.escape(sample_text) + '}').encode('ascii')
            completed, _, difference = completion_service.transform(sample, 'additional', rules)
            if not difference or completion_service.transform(completed, 'additional', rules)[2]:
                raise RuntimeError('File completion smoke test failed')
            from app.features.protokol import service as protocol
            from app.features.timesheet.calendar_ru import ProductionCalendar
            dept = {"number": "9", "employees": []}
            draft = protocol.new_draft(dept, 2026, 11, ProductionCalendar({}))
            draft["people"] = [{"name": "Test", "present": True, "reason": ""}]
            draft["other"] = "Test discussion"
            out = os.path.join(tmp, "protocol.odt")
            protocol.generate(out, dept, 2026, 11, draft)
            paragraphs = [extractText(p) for p in load(out).getElementsByType(P)]
            if not draft["planned_report"] or not all(
                line in paragraphs for line in (*draft["planned_report"].splitlines(), "Test discussion")
            ):
                raise RuntimeError("Protocol plan or document is missing")
            from pathlib import Path
            from app.features.smart_edit import service as smart_edit

            original = Path(tmp) / "smart.csv"
            edited = Path(tmp) / "smart_edited.csv"
            original.write_text("value;label\n5;example\n", encoding="utf-8")
            smart_edit.apply_edits(original, edited, [{"key": "A2", "before": "5", "after": "12"}])
            if (smart_edit.inspect_file(original).get("A2") != "5"
                    or smart_edit.inspect_file(edited) != {
                        "A1": "value", "B1": "label", "A2": "12", "B2": "example"
                    }):
                raise RuntimeError("Smart editing smoke test failed")
        if "--selftest-desktop" in sys.argv:
            from app.core import db

            db.ensure_seeded()
            window = shell.Shell()
            try:
                window.update_idletasks()
                if not window.winfo_viewable():
                    raise RuntimeError("The launcher is not visible")
            finally:
                window.destroy()
        result = {"ok": True, "version": version.APP_VERSION, "variant": variant, "features": keys}
    except Exception:
        result["error"] = traceback.format_exc()
    base = storage.app_base_dir()
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "selftest_release_result.json"), "w", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    try:
        from app.core import logging_setup
        logging_setup.setup()
    except Exception:  # noqa: BLE001 — логирование не должно мешать запуску
        pass
    if "--selftest-release" in sys.argv:
        _selftest_release()
    elif "--selftest" in sys.argv:
        _selftest()
    elif "--selftest-reestr" in sys.argv:
        _selftest_reestr()
    elif "--selftest-pril" in sys.argv:
        _selftest_pril()
    elif "--selftest-proezd" in sys.argv:
        _selftest_proezd()
    elif "--selftest-uslugi" in sys.argv:
        _selftest_uslugi()
    elif "--selftest-gos" in sys.argv:
        _selftest_gos()
    elif "--selftest-pk" in sys.argv:
        _selftest_pk()
    elif "--selftest-peresmotr" in sys.argv:
        _selftest_peresmotr()
    elif "--selftest-reestr-oplata" in sys.argv:
        _selftest_reestr_oplata()
    elif "--selftest-plany" in sys.argv:
        _selftest_plany()
    elif "--selftest-ocr" in sys.argv:
        _selftest_ocr()
    else:
        _create_app_mutex()
        from app.shell import run

        run()

