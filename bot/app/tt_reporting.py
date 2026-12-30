import os
from copy import copy
from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from app.database import BANGLADESH_TIMEZONE, get_tt_tracking_summary


PROJECT_ROOT = Path(__file__).resolve().parents[2]
BOT_ROOT = Path(__file__).resolve().parents[1]
TRACKER_TEMPLATE = Path(
    os.getenv("TT_TRACKER_TEMPLATE_PATH", "").strip()
    or PROJECT_ROOT / "TT Traker .xlsx"
)


def _report_directory() -> Path:
    configured_path = os.getenv("DATABASE_PATH", "").strip() or "data/operation.db"
    database_path = Path(configured_path)
    if not database_path.is_absolute():
        database_path = BOT_ROOT / database_path
    return database_path.parent / "tt_reports"


def _local_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BANGLADESH_TIMEZONE)
    return parsed.astimezone(BANGLADESH_TIMEZONE).replace(tzinfo=None)


def _next_data_row(sheet, key_columns: tuple[int, ...]) -> int:
    for row_number in range(sheet.max_row, 1, -1):
        if any(sheet.cell(row_number, column).value is not None for column in key_columns):
            return row_number + 1
    return 2


def _copy_row_style(sheet, source_row: int, target_row: int, columns: int) -> None:
    for column in range(1, columns + 1):
        source = sheet.cell(source_row, column)
        target = sheet.cell(target_row, column)
        if source.has_style:
            target._style = copy(source._style)
        if source.number_format:
            target.number_format = source.number_format
        if source.alignment:
            target.alignment = copy(source.alignment)


def _append_legacy_tracker_rows(workbook, records: list[dict]) -> None:
    next_rows = {
        "BL Traker": _next_data_row(workbook["BL Traker"], (1, 2)),
        "KTBL Traker": _next_data_row(workbook["KTBL Traker"], (1, 2)),
        "STL Traker": _next_data_row(workbook["STL Traker"], (1, 2)),
    }
    for record in records:
        received_at = _local_datetime(record["received_at"])
        sending_at = _local_datetime(record.get("sending_at"))
        arrival_at = _local_datetime(record.get("arrival_at"))
        completed_at = _local_datetime(record.get("completed_at"))
        role = record["source_group_role"]
        if role == "metro":
            ktbl = workbook["KTBL Traker"]
            row_number = next_rows["KTBL Traker"]
            next_rows["KTBL Traker"] += 1
            _copy_row_style(ktbl, max(2, row_number - 1), row_number, 9)
            ktbl_values = (
                received_at.date() if received_at else None,
                record["site_code"],
                record["site_name"],
                received_at.time() if received_at else None,
                arrival_at.time() if arrival_at else None,
                record["work_type"],
                record["issue"],
                record.get("employee_name") or record.get("completion_sender") or "",
                (
                    f"Completed {completed_at.strftime('%H:%M')}"
                    if completed_at
                    else "Pending"
                ),
            )
            if completed_at and record.get("completion_minutes") is not None:
                ktbl_values = (
                    *ktbl_values[:-1],
                    f"Completed {completed_at.strftime('%H:%M')} · "
                    f"{record['completion_minutes']} min",
                )
            for column, value in enumerate(ktbl_values, start=1):
                ktbl.cell(row_number, column, value)

            stl = workbook["STL Traker"]
            row_number = next_rows["STL Traker"]
            next_rows["STL Traker"] += 1
            _copy_row_style(stl, max(2, row_number - 1), row_number, 7)
            remarks = (
                f"Completed {completed_at.strftime('%H:%M')}"
                if completed_at
                else "Pending"
            )
            if arrival_at:
                remarks = f"Arrived {arrival_at.strftime('%H:%M')} · {remarks}"
            if completed_at and record.get("completion_minutes") is not None:
                remarks += f" · {record['completion_minutes']} min"
            if completed_at:
                employee = record.get("employee_name") or record.get("completion_sender")
                if employee:
                    remarks += f" · {employee}"
            stl_values = (
                received_at.date() if received_at else None,
                record["site_code"],
                record["site_name"],
                received_at.time() if received_at else None,
                record["work_type"],
                record["issue"],
                remarks,
            )
            for column, value in enumerate(stl_values, start=1):
                stl.cell(row_number, column, value)

            continue
        sheet = workbook["BL Traker"]
        row_number = next_rows["BL Traker"]
        next_rows["BL Traker"] += 1
        _copy_row_style(sheet, max(2, row_number - 1), row_number, 7)
        if role == "recharge":
            recharged_by = (
                record.get("activity_employee_name")
                or record.get("sender_name")
                or "তথ্য নেই"
            )
            remarks = f"Recharge by {recharged_by}"
        else:
            remarks = (
                f"Sending {sending_at.strftime('%H:%M')}"
                f" · {record.get('sending_minutes')} min"
                if sending_at
                else "Pending Sending"
            )
            if record.get("received_by"):
                remarks += f" · {record['received_by']}"
        if arrival_at:
            remarks += f" · Arrived {arrival_at.strftime('%H:%M')}"
        if completed_at:
            remarks += (
                f" · Completed {completed_at.strftime('%H:%M')}"
                f" · {record.get('completion_minutes')} min"
            )
            employee = record.get("employee_name") or record.get("completion_sender")
            if employee:
                remarks += f" · {employee}"
        source = record.get("source_group_name") or record.get("source_group_role")
        if role != "bl" and source:
            remarks += f" · {source}"
        values = (
            received_at.date() if received_at else None,
            record["site_code"],
            record.get("sender_name") or source,
            received_at.time() if received_at else None,
            record["work_type"],
            record["issue"],
            remarks,
        )
        for column, value in enumerate(values, start=1):
            sheet.cell(row_number, column, value)


def _append_daily_tracker_sheet(workbook, report_date: date, records: list[dict]) -> None:
    if "TT Tracker" in workbook.sheetnames:
        del workbook["TT Tracker"]
    sheet = workbook.create_sheet("TT Tracker", 0)
    sheet.merge_cells("A1:F1")
    title = sheet["A1"]
    title.value = report_date
    title.number_format = "dd-mmm-yy"
    title.font = Font(bold=True)
    title.fill = PatternFill(fill_type="solid", fgColor="F4C7AB")
    title.alignment = Alignment(horizontal="center", vertical="center")

    border = Border(
        left=Side(style="thin", color="000000"),
        right=Side(style="thin", color="000000"),
        top=Side(style="thin", color="000000"),
        bottom=Side(style="thin", color="000000"),
    )
    title.border = border
    for record in records:
        received_at = _local_datetime(record.get("received_at"))
        row = (
            received_at.date() if received_at else report_date,
            record["site_code"],
            record.get("sender_name") or record.get("source_group_name") or "",
            received_at.time() if received_at else None,
            record["work_type"],
            record.get("issue") or record.get("activity") or "",
        )
        sheet.append(row)
        row_number = sheet.max_row
        sheet.cell(row_number, 1).number_format = "dd-mmm-yy"
        sheet.cell(row_number, 4).number_format = "h:mm"
        for cell in sheet[row_number]:
            cell.alignment = Alignment(horizontal="center", vertical="center")
            cell.border = border
    for column, width in enumerate((16, 18, 22, 14, 16, 38), start=1):
        sheet.column_dimensions[chr(ord("A") + column - 1)].width = width
    sheet.row_dimensions[1].height = 20
    sheet.sheet_view.showGridLines = False


TRACKER_HEADERS = {
    "BL Traker": ("Date", "Site Code", "Sender", "Time", "Work Type", "Issue", "Remarks"),
    "KTBL Traker": ("Date", "Site Code", "Site Name", "Time", "Arrival", "Work Type", "Issue", "Employee", "Status"),
    "STL Traker": ("Date", "Site Code", "Site Name", "Time", "Work Type", "Issue", "Remarks"),
}


def _blank_tracker() -> Workbook:
    """Original template না থাকলে সাধারণ format-এ tracker বানায়।"""
    workbook = Workbook()
    workbook.remove(workbook.active)
    for title, headers in TRACKER_HEADERS.items():
        sheet = workbook.create_sheet(title)
        sheet.append(headers)
        sheet.freeze_panes = "A2"
        for index in range(len(headers)):
            sheet.column_dimensions[chr(ord("A") + index)].width = 18
    return workbook


def generate_tt_tracker(
    report_date: date,
    *,
    start_time: str = "00:00:00",
    end_time: str = "23:59:59.999999",
    output_path: Path | None = None,
) -> Path:
    """টেমপ্লেট না বদলে নির্দিষ্ট দিনের TT ও ট্র্যাকিং রিপোর্ট কপি তৈরি করুন।"""
    summary = get_tt_tracking_summary(
        report_date.isoformat(), start_time=start_time, end_time=end_time
    )
    if output_path is None:
        output_path = _report_directory() / f"TT Tracker - {report_date.isoformat()}.xlsx"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    workbook = (
        load_workbook(TRACKER_TEMPLATE) if TRACKER_TEMPLATE.is_file() else _blank_tracker()
    )
    try:
        _append_daily_tracker_sheet(workbook, report_date, summary["records"])
        _append_legacy_tracker_rows(workbook, summary["records"])
        workbook.save(output_path)
    finally:
        workbook.close()
    return output_path


def generate_tt_export(report_date: date) -> Path:
    return generate_tt_tracker(
        report_date,
        start_time="07:00:00",
        end_time="17:00:01",
        output_path=(
            _report_directory()
            / f"TT Report - {report_date.isoformat()} 0700-1700.xlsx"
        ),
    )
