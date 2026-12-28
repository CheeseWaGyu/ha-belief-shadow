"""Static checks for the Belief Shadow consumer shim and add-on packaging.

These guard the shadow-mode guarantee that no action path exists:
the shim's own source must not reference any service/action API, the
manifest it requests must carry zero actions, and the add-on must not
ask Supervisor for the Home Assistant API or a config mount.

Note: the vendored @varco/client sources (addon/vendor/) and the bundled
dist/shim.mjs DO contain action-related library code, because the library
is vendored unmodified. That is expected and documented in
addon/vendor/VENDOR.md; the shim never calls it and the grant's actions
are empty, so the Authority refuses service calls regardless. These
tests therefore inspect the shim's primary source only.

Run: python3 -m pytest tests/test_shim_static.py  (or unittest directly)
"""

import re
import unittest
from pathlib import Path

SHADOW = Path(__file__).resolve().parents[1]
ADDON = SHADOW / "addon"
SHIM = ADDON / "app" / "consumer" / "shim.mjs"
CONFIG = ADDON / "config.yaml"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class ShimSourceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.src = read(SHIM)

    def test_no_action_api_references(self) -> None:
        for forbidden in ("callService", "call_service", "cameraSnapshot", "claimShare"):
            self.assertNotIn(forbidden, self.src, f"shim must not reference {forbidden}")

    def test_manifest_actions_empty(self) -> None:
        self.assertRegex(self.src, r"actions:\s*\[\]")
        self.assertRegex(self.src, r"camera_snapshots:\s*\[\]")

    def test_manifest_read_scopes_cover_fp2_sensors(self) -> None:
        for field in ("read_entities", "subscriptions", "history"):
            self.assertRegex(self.src, rf"{field}:\s*ENTITIES")
        self.assertIn(
            "binary_sensor.bedroom_presence_sensor_fp2_f9cb_presence_sensor_",
            self.src,
        )
        self.assertRegex(self.src, r"length:\s*11")

    def test_relay_strategy_and_reconnect(self) -> None:
        self.assertIn("VarcoConnectionStrategy.Relay", self.src)
        self.assertRegex(self.src, r"reconnect:\s*true")

    def test_access_requested_at_most_once_in_code(self) -> None:
        # One call site, reached only after an initial connect failure;
        # retries after that are connect-only (no re-request loop).
        self.assertEqual(self.src.count(".requestAccess("), 1)

    def test_belief_update_signs_payload_json_verbatim(self) -> None:
        # Contract: Python sends payload_json (canonical JSON string); the
        # shim signs its UTF-8 bytes exactly and never re-serializes.
        self.assertIn("payload_json", self.src)
        self.assertNotIn("canonicalJson", self.src)
        self.assertIn("BELIEF_HA_PORT", self.src)
        self.assertNotIn("BELIEF_PORT", self.src.replace("BELIEF_HA_PORT", ""))

    def test_mock_mode_is_explicit(self) -> None:
        self.assertIn("BELIEF_SHIM_MOCK", self.src)
        self.assertIn("mock_observation", self.src)

    def test_destination_allowlist_loopback_only(self) -> None:
        # Compensating control for host_network: true (see
        # docs/security-host-network.md). Both configured destinations
        # must pass the loopback allowlist at startup, fail-closed.
        self.assertIn("assertLoopbackDestination", self.src)
        self.assertRegex(
            self.src,
            r'assertLoopbackDestination\(BRIDGE_URL, \{ protocols: \["ws:"\]',
        )
        self.assertRegex(
            self.src,
            r'assertLoopbackDestination\(BELIEF_URL, \{\s*protocols: \["http:"\],\s*pathname: "/belief"',
        )
        self.assertIn('url.hostname !== "127.0.0.1"', self.src)

    def test_no_other_network_destinations(self) -> None:
        # Every URL literal in the shim's own source is loopback, and the
        # only fetch call site targets the allowlisted BELIEF_URL.
        for literal in re.findall(r"(?:https?|wss?)://[^\s\"'`]+", self.src):
            self.assertTrue(
                literal.startswith(("http://127.0.0.1", "ws://127.0.0.1")),
                f"non-loopback URL literal in shim: {literal}",
            )
        self.assertEqual(self.src.count("fetch("), 1)
        self.assertIn("fetch(BELIEF_URL", self.src)
        for forbidden in ("net.connect", "createConnection", "dns.lookup", "dgram"):
            self.assertNotIn(forbidden, self.src)

    def test_belief_post_rejects_redirects(self) -> None:
        # A redirect from an allowed loopback endpoint must not forward the
        # signed belief payload to a different destination.
        fetch_start = self.src.index("fetch(BELIEF_URL, {")
        fetch_end = self.src.index("\n    });", fetch_start)
        fetch_options = self.src[fetch_start:fetch_end]
        self.assertRegex(fetch_options, r'\bredirect:\s*"error"')


class AddonConfigTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.config = read(CONFIG)

    def test_identity(self) -> None:
        self.assertIn('name: "Belief Shadow (phantom)"', self.config)
        self.assertIn('slug: "belief_shadow"', self.config)

    def test_no_homeassistant_api(self) -> None:
        self.assertNotRegex(self.config, r"(?m)^homeassistant_api:\s*true\s*$")
        self.assertRegex(self.config, r"(?m)^homeassistant_api:\s*false\s*$")

    def test_no_config_mount(self) -> None:
        # No Supervisor `map:` mounts at all (in particular no config mount).
        self.assertNotRegex(self.config, r"(?m)^map\s*:")
        self.assertNotIn("homeassistant_config", self.config)

    def test_host_network_with_reason(self) -> None:
        self.assertRegex(self.config, r"(?m)^host_network:\s*true\s*$")
        self.assertIn("127.0.0.1:8787", self.config)

    def test_arch_and_options(self) -> None:
        self.assertIn("- amd64", self.config)
        self.assertIn("- aarch64", self.config)
        self.assertIn('bridge_url: "ws://127.0.0.1:8787"', self.config)
        self.assertRegex(self.config, r"(?m)^\s+ha_port:\s*8123\s*$")
        self.assertNotIn("belief_port", self.config)
        self.assertRegex(self.config, r"(?m)^\s+authority_id:\s*str\?\s*$")


class PackagingTest(unittest.TestCase):
    def test_vendor_present_and_documented(self) -> None:
        client_src = ADDON / "vendor" / "packages" / "client" / "src"
        self.assertTrue((client_src / "index.ts").is_file())
        self.assertTrue((ADDON / "vendor" / "packages" / "client" / "package.json").is_file())
        vendor_md = read(ADDON / "vendor" / "VENDOR.md")
        self.assertIn("a5d40ea", vendor_md)
        self.assertIn("actions", vendor_md)

    def test_dockerfile_bundles_from_vendor(self) -> None:
        dockerfile = read(ADDON / "Dockerfile")
        self.assertIn("node:22-alpine", dockerfile)
        self.assertIn("python3", dockerfile)
        self.assertIn("COPY vendor", dockerfile)
        build_mjs = read(ADDON / "app" / "consumer" / "build.mjs")
        self.assertIn("vendor", build_mjs)
        self.assertIn('"@varco/client"', build_mjs)

    def test_run_sh_execs_python_app(self) -> None:
        run_sh = read(ADDON / "run.sh")
        self.assertIn("exec python3 -m belief.main", run_sh)
        self.assertIn("/data/options.json", run_sh)


    def test_reconnect_status_not_gated_on_connected_flag(self) -> None:
        # Regression (live 2026-12-28): the reconnecting branch clears
        # `connected`, so gating the authenticated branch on it left the
        # reported status stuck at disconnected after a real reconnect.
        shim = read(SHIM)
        self.assertNotIn("connected && /authenticated", shim)
        self.assertIn("connected = true;", shim)


    def test_sleep_entities_in_manifest(self) -> None:
        shim = read(SHIM)
        for entity in (
            "input_boolean.shui_mian_ji_ce",
            "sensor.scv37_sleep_confidence",
            "binary_sensor.scv37_doze_mode",
            "binary_sensor.scv37_interactive",
        ):
            self.assertIn(entity, shim)
        self.assertIn("SLEEP_ENTITIES", shim)


if __name__ == "__main__":
    unittest.main()
