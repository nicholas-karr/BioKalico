"""A macro error reaches Moonraker as one line (12-17: the message ended in a newline, Moonraker/tornado then
replaced the whole HTTP reason with "Unknown", so every macro refusal reached the lab as "Unknown")."""

from types import SimpleNamespace

import jinja2
import pytest

from klippy import gcode as gcode_mod
from klippy.extras import gcode_macro


class FakePrinter:
    command_error = gcode_mod.CommandError

    def __init__(self):
        self.objs = {
            "gcode": SimpleNamespace(error=gcode_mod.CommandError),
            "gcode_macro": SimpleNamespace(
                create_template_context=lambda *a: {}
            ),
        }

    def lookup_object(self, name, default=None):
        return self.objs.get(name, default)


def test_a_raised_macro_error_is_one_line():
    p = FakePrinter()
    env = jinja2.Environment("{%", "%}", "{", "}")
    env.globals["action_raise_error"] = lambda m: (_ for _ in ()).throw(
        gcode_mod.CommandError(m)
    )
    t = gcode_macro.TemplateWrapperJinja(
        p,
        env,
        "gcode_macro T1:gcode",
        "{ action_raise_error(\x27Right syringe is not mounted\x27) }",
    )
    with pytest.raises(gcode_mod.CommandError) as e:
        t.render({})
    assert "\n" not in str(e.value) and str(e.value).endswith(
        "Right syringe is not mounted"
    )
