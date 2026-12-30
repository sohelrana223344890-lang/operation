"""Workbook না থাকলে repo-র ভেতরের dataset থেকে খালি sites/site_keys table ভরে।"""
from app.database import connect
from app.import_excel import parse_coordinate
from app.site_management_system import System

KEY_HEADERS = {
    "Chittagong": ("A", "KEY Profile", "Keys Location on the Board"),
    "Hatazari Regular Key List": ("Site", "Key", "Keys Location on the Board"),
    "Keranirhat Key List": ("Site Code", "Key Name and Local number", None),
    "Sheet2": ("Site code", "Key details", "Area"),
}


def _text(value):
    return str(value).strip() if value not in (None, "") else None


def load_embedded_data() -> tuple[int, int]:
    """শুধু খালি table ভরে, তাই admin-এর করা edit কখনো overwrite হয় না।"""
    with connect() as connection:
        need_sites = not connection.execute("SELECT 1 FROM sites LIMIT 1").fetchone()
        need_keys = not connection.execute("SELECT 1 FROM site_keys LIMIT 1").fetchone()
    if not (need_sites or need_keys):
        return 0, 0

    sites, keys = {}, []
    for record in System().records:
        data = {str(name).strip(): value for name, value in record["data"]}
        if need_sites and record["kind"] == "master" and record["sheet"] == "Sites":
            lat = parse_coordinate(data.get("LAT"))
            lon = parse_coordinate(data.get("LONG"))
            if lat is None or lon is None:
                continue
            for column in ("2G Site code", "4G site code"):
                code = _text(data.get(column))
                if code:
                    sites[code.upper()] = (
                        code, _text(data.get("Generic ID")), _text(data.get("Address")),
                        lat, lon, _text(data.get("O&M Office")),
                        _text(data.get("District")), _text(data.get("Thana")), "Sites",
                    )
        elif need_keys and record["kind"] == "keys" and record["sheet"] in KEY_HEADERS:
            code_name, detail_name, board_name = KEY_HEADERS[record["sheet"]]
            code, detail = _text(data.get(code_name)), _text(data.get(detail_name))
            if code and detail:
                keys.append((code, detail, _text(data.get(board_name)), record["sheet"]))

    with connect() as connection:
        connection.executemany(
            "INSERT OR IGNORE INTO sites (site_code, site_name, address, latitude, "
            "longitude, office, district, thana, source_sheet) VALUES (?,?,?,?,?,?,?,?,?)",
            sites.values(),
        )
        connection.executemany(
            "INSERT OR IGNORE INTO site_keys (site_code, key_details, board_location, "
            "source_sheet) VALUES (?,?,?,?)",
            keys,
        )
    return len(sites), len(keys)
