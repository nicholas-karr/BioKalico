"""MATERIAL_SET_SLOT: the G-code form of the materials/set_slot endpoint (HEAD_LOAD MATERIAL= uses it)."""
import pathlib
import typing

import pytest
from klippy_testing import FakeWebRequest, PrinterShim

from test_materials import _load_materials


def test_material_set_slot_by_id_or_slicer_token(
    config_root: typing.Annotated[pathlib.Path, "test_configs/materials"],
    tmp_path,
):
    start_args = {"config_file": str(config_root / "printer.cfg")}
    with PrinterShim(start_args) as printer:
        config = printer.lookup_object("configfile").read_main_config()
        m = _load_materials(printer, config, tmp_path / "state.cfg")
        wh = printer.lookup_object("webhooks").endpoints
        wh["materials/set_definition"](FakeWebRequest({
            "id": "gel", "display_name": "Gel",
            "params": {"channel_type": "liquid", "slicer_token": "LIQUID_GEL_PRINTESS"}}))
        printer.call("MATERIAL_SET_SLOT GROUP=toolhead1 SLOT=1 MATERIAL=pla AMOUNT=50")
        st = m.get_status(0.0)
        slot = st["slot_groups"]["toolhead1"]["slots"][0]
        assert slot["material"] == "pla" and slot["amount"] == 50
        assert slot["date_inserted"] is not None
        printer.call("MATERIAL_SET_SLOT GROUP=toolhead1 SLOT=1 MATERIAL=LIQUID_GEL_PRINTESS")
        assert m.get_status(0.0)["slot_groups"]["toolhead1"]["slots"][0]["material"] == "gel"
        printer.call("MATERIAL_SET_SLOT GROUP=toolhead1 SLOT=1 MATERIAL=")
        assert m.get_status(0.0)["slot_groups"]["toolhead1"]["slots"][0]["material"] is None
        with pytest.raises(Exception, match="Unknown material 'nope'"):
            printer.call("MATERIAL_SET_SLOT GROUP=toolhead1 SLOT=1 MATERIAL=nope")
        # saved: a restart keeps it
        printer.call("MATERIAL_SET_SLOT GROUP=sla SLOT=1 MATERIAL=resin_a")
        assert "resin_a" in (tmp_path / "state.cfg").read_text()
