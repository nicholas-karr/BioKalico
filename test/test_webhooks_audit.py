import os
import socket

from klippy import webhooks


def test_peer_of_a_unix_socket_is_found():
    a, b = socket.socketpair(socket.AF_UNIX)
    try:
        text = webhooks.describe_peer(a)
    finally:
        a.close()
        b.close()
    assert "pid=%d" % os.getpid() in text
    assert "uid=%d" % os.getuid() in text
    assert "(%d)" % os.getpid() in text


def test_peer_of_a_socket_without_credentials_is_unknown():
    a, b = socket.socketpair(socket.AF_UNIX)
    a.close()
    b.close()
    assert webhooks.describe_peer(a) == "peer unknown"


class FakeRequest:
    def __init__(self, method, params):
        self.method = method
        self.params = params

    def get_method(self):
        return self.method


def summarize(method, params):
    client = object.__new__(webhooks.ClientConnection)
    return client._summarize(FakeRequest(method, params))


def test_gcode_script_is_summarized_on_one_line():
    text = summarize("gcode/script", {"script": "G90\nG0 X30 Y120 F6000\nM400"})
    assert text == "G90 | G0 X30 Y120 F6000 | M400"


def test_long_scripts_are_cut():
    text = summarize("gcode/script", {"script": "G1 X1\n" * 400})
    assert text.endswith("...") and len(text) < 700


def test_other_commands_show_their_parameters():
    assert summarize("emergency_stop", {}) == "{}"


def test_the_commands_that_move_or_restart_are_audited():
    for method in ("gcode/script", "gcode/restart", "gcode/firmware_restart"):
        assert method in webhooks.AUDITED_METHODS
    assert "objects/query" not in webhooks.AUDITED_METHODS
