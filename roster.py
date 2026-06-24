import csv
import hashlib
from pathlib import Path
from typing import Any, Iterable


HEADERS = (
    "人员类型",
    "机构编号",
    "姓名",
    "状态",
    "可处理新群",
    "飞书OpenID（可选）",
    "备注",
)

TYPE_ALIASES = {
    "student": "student",
    "学生": "student",
    "teaching_teacher": "teaching_teacher",
    "教学老师": "teaching_teacher",
    "兼职教学老师": "teaching_teacher",
    "老师": "teaching_teacher",
    "academic_admin": "academic_admin",
    "教务": "academic_admin",
    "教务老师": "academic_admin",
    "other": "other",
    "其他": "other",
}
STATUS_ALIASES = {
    "active": "active",
    "启用": "active",
    "活动": "active",
    "在读": "active",
    "在职": "active",
    "inactive": "inactive",
    "停用": "inactive",
    "结课": "inactive",
    "离职": "inactive",
}
TRUE_VALUES = {"1", "true", "yes", "y", "是", "可", "启用"}
FALSE_VALUES = {"", "0", "false", "no", "n", "否", "不可", "停用"}
OPEN_ID_HEADERS = {
    "飞书OpenID（可选）",
    "飞书OpenID(可选)",
    "飞书OpenID",
}


def clean_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def parse_boolean(value: Any, row_number: int) -> bool:
    text = clean_cell(value).lower()
    if text in TRUE_VALUES:
        return True
    if text in FALSE_VALUES:
        return False
    raise ValueError(
        f"第 {row_number} 行“可处理新群”无法识别：{value}"
    )


def normalize_record(
    record: dict[str, Any], row_number: int
) -> dict[str, Any]:
    raw_type = clean_cell(record.get("人员类型"))
    raw_status = clean_cell(record.get("状态") or "active")
    person_type = TYPE_ALIASES.get(raw_type.lower()) or TYPE_ALIASES.get(
        raw_type
    )
    status = STATUS_ALIASES.get(raw_status.lower()) or STATUS_ALIASES.get(
        raw_status
    )
    if not person_type:
        raise ValueError(
            f"第 {row_number} 行人员类型无法识别：{raw_type}"
        )
    if not status:
        raise ValueError(f"第 {row_number} 行状态无法识别：{raw_status}")
    open_id = ""
    for header in OPEN_ID_HEADERS:
        if header in record:
            open_id = clean_cell(record.get(header))
            break
    return {
        "person_type": person_type,
        "organization_id": clean_cell(record.get("机构编号")),
        "name": clean_cell(record.get("姓名")),
        "status": status,
        "can_handle_new_groups": parse_boolean(
            record.get("可处理新群"), row_number
        ),
        "open_id": open_id,
        "notes": clean_cell(record.get("备注")),
    }


def _validate_headers(headers: Iterable[Any]) -> list[str]:
    normalized = [clean_cell(value) for value in headers]
    required = {"人员类型", "机构编号", "姓名", "状态", "可处理新群"}
    missing = sorted(required - set(normalized))
    if missing:
        raise ValueError("名册缺少字段：" + ", ".join(missing))
    if not set(normalized).intersection(OPEN_ID_HEADERS):
        raise ValueError("名册缺少字段：飞书OpenID（可选）")
    return normalized


def read_csv(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames is None:
            raise ValueError("CSV 没有表头")
        _validate_headers(reader.fieldnames)
        return [
            normalize_record(record, row_number)
            for row_number, record in enumerate(reader, start=2)
            if any(clean_cell(value) for value in record.values())
        ]


def read_xlsx(path: Path) -> list[dict[str, Any]]:
    try:
        from openpyxl import load_workbook
    except ImportError as error:
        raise RuntimeError(
            "读取 .xlsx 需要 openpyxl，请重新运行 setup.ps1"
        ) from error
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook.active
        iterator = sheet.iter_rows(values_only=True)
        try:
            headers = _validate_headers(next(iterator))
        except StopIteration as error:
            raise ValueError("Excel 名册为空") from error
        rows: list[dict[str, Any]] = []
        for row_number, values in enumerate(iterator, start=2):
            if not any(clean_cell(value) for value in values):
                continue
            record = {
                header: values[index] if index < len(values) else None
                for index, header in enumerate(headers)
            }
            rows.append(normalize_record(record, row_number))
        return rows
    finally:
        workbook.close()


def read_roster(path: Path | str) -> tuple[list[dict[str, Any]], str]:
    source = Path(path).resolve()
    if not source.exists():
        raise FileNotFoundError(f"名册不存在：{source}")
    suffix = source.suffix.lower()
    if suffix == ".csv":
        rows = read_csv(source)
    elif suffix == ".xlsx":
        rows = read_xlsx(source)
    else:
        raise ValueError("名册只支持 .csv 或 .xlsx")
    if not rows:
        raise ValueError("名册没有数据行")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    return rows, digest
