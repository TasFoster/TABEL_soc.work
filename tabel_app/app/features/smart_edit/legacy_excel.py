"""Преобразование Excel 97–2003 для визуального редактора."""

import io
import os
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path
from struct import error as StructError
from struct import unpack_from
from tempfile import TemporaryDirectory

from xlrd.compdoc import CompDoc, CompDocError

from ...core.desktop import system_process_env

LIMITS = 65_536, 256
_PROFILE = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
  <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
    <prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop>
    <prop oor:name="DisableActiveContent" oor:op="fuse"><value>true</value></prop>
    <prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Calc/Content/Update">
    <prop oor:name="Link" oor:op="fuse"><value>3</value></prop>
  </item>
</oor:items>
"""
_EXCEL = r"""
$ErrorActionPreference = 'Stop'
$excel = New-Object -ComObject Excel.Application
try {
    $excel.AutomationSecurity = 3
    $excel.EnableEvents = $false
    $excel.DisplayAlerts = $false
    $book = $excel.Workbooks.Open($env:TABEL_CONVERT_SOURCE, 0, $true,
        [Type]::Missing, '', '', $true)
    try {
        if ($env:TABEL_CONVERT_FORMAT -eq "56") { $excel.CalculateFull() }
        $book.SaveAs($env:TABEL_CONVERT_TARGET, [int]$env:TABEL_CONVERT_FORMAT)
    } finally {
        $book.Close($false)
    }
} finally {
    $excel.Quit()
}
"""


def validate(path):
    """Проверить заголовок BIFF8 и исключить активные и подписанные книги."""
    try:
        doc = CompDoc(path.read_bytes(), logfile=io.StringIO())
        entries = {item.name.casefold() for item in doc.dirlist if item.etype}
        workbook = doc.get_named_stream("Workbook")
    except (CompDocError, ValueError, IndexError, StructError) as exc:
        raise ValueError("Не удалось прочитать книгу Excel 97–2003.") from exc
    if not workbook or not workbook.startswith(b"\x09\x08") or workbook[4:6] != b"\x00\x06":
        raise ValueError("Файл должен быть книгой Excel 97–2003 (.xls).")
    if any("digitalsignature" in name or name in {"_vba_project_cur", "vba", "_vba_project"}
           for name in entries):
        raise ValueError("Книги XLS с макросами или цифровой подписью нельзя редактировать.")
    # BOUNDSHEET хранит тип каждого листа, включая макролисты Excel 4.0.
    offset = 0
    while offset + 4 <= len(workbook):
        record, size = unpack_from("<HH", workbook, offset)
        offset += 4
        if offset + size > len(workbook):
            break
        if record == 0x000A:  # EOF: конец общих данных книги
            return
        if record == 0x002F:  # FILEPASS
            raise ValueError("Снимите пароль с книги XLS перед редактированием.")
        if record == 0x0085 and size >= 6 and workbook[offset + 5] in {1, 6}:
            raise ValueError("Книги XLS с макросами нельзя редактировать.")
        offset += size
    raise ValueError("Повреждена структура книги XLS.")


def _calc_path():
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found or os.name != "nt":
        return found
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(variable)
        if root:
            candidate = Path(root) / "LibreOffice/program/soffice.com"
            if candidate.is_file():
                return str(candidate)


def convert(source, directory, suffix):
    source = source.resolve()
    directory.mkdir()
    target = directory / (source.stem + suffix)
    calc = _calc_path()
    env = system_process_env()
    if calc:
        profile = directory / "profile"
        user = profile / "user"
        user.mkdir(parents=True)
        (user / "registrymodifications.xcu").write_text(_PROFILE, encoding="utf-8")
        export = "xlsx:Calc MS Excel 2007 XML" if suffix == ".xlsx" else "xls:MS Excel 97"
        command = [
            calc, "-env:UserInstallation=" + profile.as_uri(), "--headless", "--norestore",
            "--convert-to", export, "--outdir", str(directory), str(source),
        ]
        error = "LibreOffice Calc не смог преобразовать книгу XLS."
    elif os.name == "nt":
        env.update(TABEL_CONVERT_SOURCE=str(source), TABEL_CONVERT_TARGET=str(target),
                   TABEL_CONVERT_FORMAT="51" if suffix == ".xlsx" else "56")
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _EXCEL]
        error = "Excel не смог преобразовать книгу XLS. Проверьте установку Excel или LibreOffice Calc."
    else:
        raise ValueError("Для редактирования файлов XLS установите LibreOffice Calc.")
    try:
        subprocess.run(command, check=True, timeout=120, env=env, capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(error) from exc
    if not target.is_file() or target.stat().st_size == 0:
        raise ValueError(error)
    if suffix == ".xls":
        validate(target)
    return target


@contextmanager
def open_as_xlsx(source):
    validate(source)
    with TemporaryDirectory() as folder:
        yield convert(source, Path(folder) / "import", ".xlsx")
