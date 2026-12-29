"""
Unit tests for SNMP checker including multi-core CPU discovery.
"""

import asyncio
import gc
import logging
import socket
import threading
import unittest
from unittest.mock import patch, MagicMock, AsyncMock

from pyasn1.codec.ber import decoder, encoder
from pysnmp.proto import api

from app.checkers.snmp import check_snmp

_V2C = api.PROTOCOL_MODULES[api.SNMP_VERSION_2C]


class Agent:
    """A small SNMP agent on a local UDP port, so replies have the library's real shape."""

    host = "127.0.0.2"   # 127.0.0.1 returns mock metrics

    def __init__(self, cores, bulk=True, processor_devices=0, last=False, missing=()):
        self.bulk = bulk
        ucd, host = "1.3.6.1.4.1.2021", "1.3.6.1.2.1.25"
        integers = {f"{ucd}.11.9.0": 10, f"{ucd}.11.10.0": 5, f"{ucd}.4.5.0": 8000000, f"{ucd}.4.6.0": 4000000,
                    f"{ucd}.9.1.9.1": 40, f"{ucd}.9.1.6.1": 9000000, f"{ucd}.4.14.0": 0, f"{ucd}.4.15.0": 0}
        integers.update({f"{host}.3.3.1.2.{196608 + n}": 7 for n in range(cores)})
        rows = {oid: _V2C.Integer(value) for oid, value in integers.items()}
        rows[f"{host}.1.1.0"] = _V2C.TimeTicks(99999)
        for n in range(processor_devices):
            rows[f"{host}.3.2.1.2.{n + 1}"] = _V2C.ObjectIdentifier(f"{host}.3.1.3")
        rows[f"{host}.3.2.1.2.900"] = _V2C.ObjectIdentifier(f"{host}.3.1.4")   # a network card
        self.rows = {tuple(map(int, oid.split("."))): value for oid, value in rows.items() if not oid.startswith(missing)}
        # `last`: nothing follows the processor table, so the agent answers endOfMibView
        self.walkable = sorted(o for o in self.rows if not last or o[:7] != (1, 3, 6, 1, 4, 1, 2021))

    def __enter__(self):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind((self.host, 0))
        self.socket.settimeout(0.2)
        self.port = self.socket.getsockname()[1]
        self.running = True
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.running = False
        self.thread.join()
        self.socket.close()

    def _after(self, oid, count):
        found = [(o, self.rows[o]) for o in self.walkable if o > oid][:count]
        return found or [(oid, _V2C.EndOfMibView())]

    def _serve(self):
        while self.running:
            try:
                data, client = self.socket.recvfrom(65535)
            except TimeoutError:
                continue
            message, _ = decoder.decode(data, asn1Spec=_V2C.Message())
            request = _V2C.apiMessage.get_pdu(message)
            reply = _V2C.apiMessage.get_response(message)
            pdu = _V2C.apiMessage.get_pdu(reply)
            if request.isSameTypeWith(_V2C.GetBulkRequestPDU()):
                asked = tuple(_V2C.apiBulkPDU.get_varbinds(request)[0][0])
                if self.bulk:
                    result = self._after(asked, int(_V2C.apiBulkPDU.get_max_repetitions(request)))
                else:
                    result = [(asked, _V2C.Null(""))]
                    _V2C.apiPDU.set_error_status(pdu, 5)
            elif request.isSameTypeWith(_V2C.GetNextRequestPDU()):
                result = self._after(tuple(_V2C.apiPDU.get_varbinds(request)[0][0]), 1)
            else:
                result = [(oid, self.rows.get(tuple(oid), _V2C.NoSuchInstance(""))) for oid, _ in _V2C.apiPDU.get_varbinds(request)]
            _V2C.apiPDU.set_varbinds(pdu, result)
            self.socket.sendto(encoder.encode(reply), client)


class TestSnmpChecker(unittest.IsolatedAsyncioTestCase):

    async def test_this_server_gets_no_invented_figures(self):
        from app.checkers.ssh import check_ssh
        for result in (await check_snmp("127.0.0.1", port=1), await check_ssh("localhost", "u", password="p", port=1)):
            self.assertEqual((result.status, result.details), ("down", {}))

    async def test_cores_come_from_the_processor_table(self):
        with Agent(cores=8) as agent:
            res = await check_snmp(agent.host, port=agent.port)
        self.assertEqual(res.status, "up")
        self.assertEqual(res.details["cpu_percent"], 15.0)
        self.assertEqual(res.details["cpu_cores"], 8)
        self.assertEqual(res.details["mem_percent"], 50.0)

    async def test_a_figure_that_the_agent_does_not_send_is_not_zero(self):
        """Without "disk /" in snmpd.conf the disk showed 0% used, so a full disk looked empty."""
        ucd = "1.3.6.1.4.1.2021"
        with Agent(cores=2, missing=(f"{ucd}.9.",)) as agent:
            res = await check_snmp(agent.host, port=agent.port)
        self.assertEqual((res.status, res.details["cpu_percent"], res.details["mem_percent"]), ("up", 15.0, 50.0))
        self.assertEqual((res.details["disk_percent"], res.details["disk_total_gb"]), (None, None))
        with Agent(cores=0, missing=(ucd,)) as switch:
            res = await check_snmp(switch.host, port=switch.port)
        self.assertEqual(res.status, "up")
        self.assertEqual([res.details[k] for k in ("cpu_percent", "mem_percent", "ram_total_gb")], [None] * 3)

    async def test_cores_beyond_one_response(self):
        with Agent(cores=150) as agent:
            res = await check_snmp(agent.host, port=agent.port)
        self.assertEqual(res.details["cpu_cores"], 150)

    async def test_cores_without_getbulk(self):
        with Agent(cores=4, bulk=False) as agent:
            res = await check_snmp(agent.host, port=agent.port)
        self.assertEqual(res.details["cpu_cores"], 4)

    async def test_cores_from_the_device_table(self):
        with Agent(cores=0, processor_devices=6) as agent:
            res = await check_snmp(agent.host, port=agent.port)
        self.assertEqual(res.details["cpu_cores"], 6)

    async def test_processor_table_at_the_end_of_the_mib(self):
        with Agent(cores=2, last=True) as agent:
            res = await check_snmp(agent.host, port=agent.port)
        self.assertEqual(res.details["cpu_cores"], 2)

    def test_check_leaves_no_pending_tasks(self):
        """The worker closes its event loop after every check; leftovers fill the log."""
        messages = []
        with Agent(cores=2) as agent, \
                patch.object(logging.getLogger("asyncio"), "error", lambda *a, **k: messages.append(a)):
            loop = asyncio.new_event_loop()
            result = loop.run_until_complete(check_snmp(agent.host, port=agent.port))
            loop.close()
            gc.collect()
        self.assertEqual(result.status, "up")
        self.assertEqual(messages, [])

    @patch("app.checkers.snmp.bulkCmd", new_callable=AsyncMock)
    @patch("app.checkers.snmp.getCmd", new_callable=AsyncMock)
    @patch("app.checkers.snmp._make_target", new_callable=AsyncMock)
    async def test_snmp_memory_calculation_with_buffers_and_cached(self, mock_target, mock_get_cmd, mock_bulk_cmd):
        mock_target.return_value = MagicMock()
        # [0] ssCpuUser, [1] ssCpuSystem, [2] memTotalReal, [3] memAvailReal, [4] dskPercent, [5] hrSystemUptime, [6] dskTotal, [7] memBuffer, [8] memCached
        # Total: 16 GB = 16384000 kB. Free: 2 GB, Buffer: 1 GB, Cached: 5 GB -> Effective free: 8 GB -> 50% usage
        var_binds_get = [
            (MagicMock(), 5),
            (MagicMock(), 5),
            (MagicMock(), 16384000),
            (MagicMock(), 2048000),
            (MagicMock(), "50.0"),
            (MagicMock(), 8640000),
            (MagicMock(), 100000000),
            (MagicMock(), 1024000),
            (MagicMock(), 5120000),
        ]
        mock_get_cmd.return_value = (None, None, 0, var_binds_get)
        mock_bulk_cmd.return_value = (None, None, 0, [])

        res = await check_snmp("192.168.1.102", community="public")
        self.assertEqual(res.status, "up")
        self.assertEqual(res.details.get("mem_percent"), 50.0)
        self.assertEqual(res.details.get("ram_total_gb"), 15.6)

    @patch("app.checkers.snmp.bulkCmd", new_callable=AsyncMock)
    @patch("app.checkers.snmp.getCmd", new_callable=AsyncMock)
    @patch("app.checkers.snmp._make_target", new_callable=AsyncMock)
    async def test_snmp_memory_never_negative_when_free_exceeds_total(self, mock_target, mock_get_cmd, mock_bulk_cmd):
        mock_target.return_value = MagicMock()
        # Simulated host where free was reported greater than total (e.g. swap free included or misconfigured OID)
        # Total: 16384000 kB, Avail: 18000000 kB
        var_binds_get = [
            (MagicMock(), 2),
            (MagicMock(), 1),
            (MagicMock(), 16384000),
            (MagicMock(), 18000000),
            (MagicMock(), "20.0"),
            (MagicMock(), 8640000),
            (MagicMock(), 100000000),
            (MagicMock(), 0),
            (MagicMock(), 0),
        ]
        mock_get_cmd.return_value = (None, None, 0, var_binds_get)
        mock_bulk_cmd.return_value = (None, None, 0, [])

        res = await check_snmp("192.168.1.103", community="public")
        self.assertEqual(res.status, "up")
        self.assertEqual(res.details.get("mem_percent"), 0.0)
        self.assertGreaterEqual(res.details.get("mem_percent"), 0.0)


if __name__ == "__main__":
    unittest.main()
