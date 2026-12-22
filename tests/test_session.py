from collections import namedtuple

import psutil

from blurit.session import session_from_connections

Addr = namedtuple("Addr", "ip port")
Conn = namedtuple("Conn", "status laddr raddr pid")
EST = psutil.CONN_ESTABLISHED


def c(lport, rip, rport, pid=10, status=EST):
    return Conn(status, Addr("100.64.0.2", lport), Addr(rip, rport), pid)


def test_direct_ip_connection():
    assert session_from_connections([c(21118, "100.101.1.2", 50000)], {10}, False)[0]


def test_relay_connection():
    assert session_from_connections([c(50001, "1.2.3.4", 21117)], {10}, False)[0]


def test_only_rendezvous_is_not_a_session_even_with_leftover_cm():
    conns = [c(50002, "1.2.3.4", 21116), c(50003, "1.2.3.4", 21115)]
    assert not session_from_connections(conns, {10}, True)[0]


def test_p2p_needs_connection_manager():
    conns = [c(50004, "5.6.7.8", 40000)]
    assert session_from_connections(conns, {10}, True)[0]
    assert not session_from_connections(conns, {10}, False)[0]


def test_ignores_other_processes_and_closed_connections():
    conns = [c(50005, "1.2.3.4", 21117, pid=99), c(21118, "1.2.3.4", 1, status="TIME_WAIT")]
    assert not session_from_connections(conns, {10}, True)[0]


def test_only_rustdesk_is_asked_for_its_command_line(monkeypatch):
    from blurit import session

    class P:
        def __init__(self, pid, name, cmd):
            self.pid, self.info, self.cmd = pid, {"name": name}, cmd

        def cmdline(self):
            if self.cmd is None:
                raise AssertionError("slow call on an unrelated process")
            return self.cmd

    monkeypatch.setattr(session.psutil, "process_iter", lambda attrs: [
        P(1, "chrome.exe", None), P(2, "RustDesk.exe", ["rustdesk.exe", "--cm"]), P(3, "rustdesk.exe", ["rustdesk.exe"])])
    assert session._rustdesk_processes({"rustdesk.exe"}) == ({2, 3}, True)
