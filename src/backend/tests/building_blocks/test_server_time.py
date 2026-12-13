from datetime import UTC, datetime

from edgemint.building_blocks.app import server_time_header_value


def test_server_time_header_is_utc() -> None:
    stamp = server_time_header_value(datetime(2026, 12, 13, 8, 15, tzinfo=UTC))
    parsed = datetime.fromisoformat(stamp)
    assert parsed == datetime(2026, 12, 13, 8, 15, tzinfo=UTC)
