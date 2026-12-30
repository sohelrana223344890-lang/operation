import argparse
import logging
import os
import re
from io import BytesIO
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.workbook import Workbook

from app.database import connect, initialize_database


def load_xlsx(workbook_path: Path) -> Workbook:
    """এক্সটেনশন অস্বাভাবিক হলেও Excel ফাইলের bytes থেকে workbook খুলুন।"""
    return load_workbook(
        BytesIO(workbook_path.read_bytes()),
        read_only=True,
        data_only=True,
    )


def normalized(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def parse_coordinate(value: Any) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def import_sites(workbook_path: Path, *, update_existing: bool = True) -> int:
    """মূল site workbook-এর Sites tab থেকে 2G/4G code ও অবস্থান নিন।"""
    workbook = load_xlsx(workbook_path)
    try:
        sheet = workbook["Sites"]
        headers = {
            normalized(cell.value): cell.column - 1
            for cell in sheet[1]
            if cell.value is not None
        }

        def column(*names: str) -> int | None:
            for name in names:
                if normalized(name) in headers:
                    return headers[normalized(name)]
            return None

        code_columns = [
            index
            for index in (
                column("2G Site code"),
                column("4G site code"),
            )
            if index is not None
        ]
        name_column = column("Generic ID")
        address_column = column("Address")
        latitude_column = column("LAT", "Latitude")
        longitude_column = column("LONG", "Longitude")
        office_column = column("O&M Office")
        district_column = column("District")
        thana_column = column("Thana")

        if not code_columns or latitude_column is None or longitude_column is None:
            raise ValueError("Sites tab-এ site code/latitude/longitude কলাম পাওয়া যায়নি।")

        records: dict[str, tuple[Any, ...]] = {}
        for row in sheet.iter_rows(min_row=2, values_only=True):
            name = row[name_column] if name_column is not None else None
            address = row[address_column] if address_column is not None else None
            latitude = parse_coordinate(row[latitude_column])
            longitude = parse_coordinate(row[longitude_column])
            office = row[office_column] if office_column is not None else None
            district = row[district_column] if district_column is not None else None
            thana = row[thana_column] if thana_column is not None else None
            if latitude is None or longitude is None:
                continue
            for index in code_columns:
                if index >= len(row) or row[index] is None:
                    continue
                site_code = str(row[index]).strip()
                if not site_code:
                    continue
                records[site_code.upper()] = (
                    site_code,
                    str(name).strip() if name else None,
                    str(address).strip() if address else None,
                    latitude,
                    longitude,
                    str(office).strip() if office else None,
                    str(district).strip() if district else None,
                    str(thana).strip() if thana else None,
                    sheet.title,
                )
    finally:
        workbook.close()

    conflict_action = (
        """
        ON CONFLICT(site_code) DO UPDATE SET
            site_name = excluded.site_name,
            address = excluded.address,
            latitude = excluded.latitude,
            longitude = excluded.longitude,
            office = excluded.office,
            district = excluded.district,
            thana = excluded.thana,
            source_sheet = excluded.source_sheet
        """
        if update_existing
        else """
        ON CONFLICT(site_code) DO UPDATE SET
            district = COALESCE(NULLIF(sites.district, ''), NULLIF(excluded.district, ''), sites.district),
            thana = COALESCE(NULLIF(sites.thana, ''), NULLIF(excluded.thana, ''), sites.thana)
        WHERE
            (COALESCE(sites.district, '') = '' AND COALESCE(excluded.district, '') <> '')
            OR (COALESCE(sites.thana, '') = '' AND COALESCE(excluded.thana, '') <> '')
        """
    )
    with connect() as connection:
        cursor = connection.executemany(
            f"""
            INSERT INTO sites
                (site_code, site_name, address, latitude, longitude, office,
                 district, thana, source_sheet)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            {conflict_action}
            """,
            records.values(),
        )
    return cursor.rowcount


def ensure_site_area_data_loaded(workbook_path: Path | None = None) -> int:
    """Site workbook থেকে missing site ও area metadata DB-তে লোড করুন।"""
    initialize_database()
    source = workbook_path or Path(
        os.getenv("SITE_WORKBOOK_PATH", "").strip()
        or Path(__file__).resolve().parents[2] / "ON AIR SITES DETAILS _250630.xlsx"
    )
    if not source.is_file():
        logging.warning("Site workbook not found: %s", source)
        return 0
    return import_sites(source, update_existing=False)


KEY_COLUMNS = {
    "chittagong": (0, 1, 2),
    "hatazari regular key list": (1, 2, 3),
    "keranirhat key list": (1, 2, 3),
    "hatazari old key status": (1, 2, None),
}


def import_keys(workbook_path: Path) -> int:
    """চিহ্নিত key-list tabs থেকে site-code অনুযায়ী চাবির তথ্য নিন।"""
    workbook = load_xlsx(workbook_path)
    imported: list[tuple[str, str, str | None, str]] = []
    try:
        for sheet in workbook.worksheets:
            sheet_key = normalized(sheet.title)
            if sheet_key in KEY_COLUMNS:
                code_index, details_index, board_index = KEY_COLUMNS[sheet_key]
                for row in sheet.iter_rows(min_row=2, values_only=True):
                    if code_index >= len(row) or details_index >= len(row):
                        continue
                    site_code = row[code_index]
                    details = row[details_index]
                    if not site_code or not details:
                        continue
                    board = (
                        row[board_index]
                        if board_index is not None and board_index < len(row)
                        else None
                    )
                    imported.append(
                        (
                            str(site_code).strip(),
                            str(details).strip(),
                            str(board).strip() if board else None,
                            sheet.title.strip(),
                        )
                    )
            elif sheet_key == "sheet2":
                for row in sheet.iter_rows(min_row=2, values_only=True):
                    for code_index, details_index, area_index in (
                        (0, 1, 2),
                        (4, 5, 6),
                    ):
                        if (
                            code_index < len(row)
                            and details_index < len(row)
                            and row[code_index]
                            and row[details_index]
                        ):
                            area = row[area_index] if area_index < len(row) else None
                            imported.append(
                                (
                                    str(row[code_index]).strip(),
                                    str(row[details_index]).strip(),
                                    str(area).strip() if area else None,
                                    sheet.title.strip(),
                                )
                            )
    finally:
        workbook.close()

    with connect() as connection:
        connection.executemany(
            """
            INSERT INTO site_keys (site_code, key_details, board_location, source_sheet)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(site_code, key_details, source_sheet) DO UPDATE SET
                board_location = excluded.board_location
            """,
            imported,
        )
    return len(imported)


def ensure_site_keys_data_loaded(workbook_path: Path | None = None) -> int:
    """Configured key workbook থেকে site key data DB-তে লোড করুন।"""
    initialize_database()
    source = workbook_path or Path(
        os.getenv("KEY_WORKBOOK_PATH", "").strip()
        or Path(__file__).resolve().parents[2] / ".xlsx"
    )
    if not source.is_file():
        logging.warning("Site key workbook not found: %s", source)
        return 0
    return import_keys(source)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Excel থেকে OPERATION site code ও key data SQLite-এ আমদানি করুন।"
    )
    parser.add_argument("--sites", type=Path, required=True, help="Sites workbook-এর path")
    parser.add_argument("--keys", type=Path, required=True, help="Keys workbook-এর path")
    args = parser.parse_args()

    initialize_database()
    site_count = import_sites(args.sites)
    key_count = import_keys(args.keys)
    print(f"সাইট কোড আপডেট: {site_count}")
    print(f"চাবির রেকর্ড আপডেট: {key_count}")


if __name__ == "__main__":
    main()
