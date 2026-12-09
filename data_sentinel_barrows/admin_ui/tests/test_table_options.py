import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils.table_options import table_option, table_options  # noqa: E402

PRD = "comms_media_prd.exposure_data_asset."


def test_table_option_shows_short_name_and_keeps_full_name():
    opt = table_option(PRD + "bronze_barrows_campaign")
    assert opt == {
        "label": "bronze_barrows_campaign",
        "value": PRD + "bronze_barrows_campaign",
        "title": PRD + "bronze_barrows_campaign",
        "search": PRD + "bronze_barrows_campaign",
    }


def test_table_options_sorts_dedupes_and_skips_blanks():
    opts = table_options([
        PRD + "bronze_barrows_placement",
        "",
        None,
        PRD + "bronze_barrows_campaign",
        PRD.upper() + "BRONZE_BARROWS_CAMPAIGN",
    ])
    assert [o["label"] for o in opts] == ["bronze_barrows_campaign", "bronze_barrows_placement"]
    assert [o["value"] for o in opts] == [PRD + "bronze_barrows_campaign", PRD + "bronze_barrows_placement"]


def test_table_options_disambiguates_same_table_name():
    opts = table_options(["c.a.events", "c.b.events", "c.a.orders"])
    assert [o["label"] for o in opts] == ["a.events", "b.events", "orders"]
