"""Regression test for InternetSim.

Runs the two official examples in description/ through Main.py (the documented
entry point) and checks the BGP behaviour they are meant to show, using only
the standard library:

    python -m unittest discover -s tests -v
"""

import configparser
import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Default policy in AS.filterIn: localPref customer > peer > provider
DEFAULT_LOCAL_PREF = {"customer": 100, "peer": 80, "provider": 60}

ROUTES_HEADER = re.compile(r"^AS (\d+)'s route to (\S+):$")
ROUTE_LINE = re.compile(r"^Route\(prefix=(\S+), origin=(\w+), localPref=(\d+), ASPath=([\d ]*), community=(.*)\)$")


def path(*ASNs):
    return tuple(ASNs)


def load_relationships(ASRelFilePath):
    """Return ({(x, y): role of y seen from x}, ASNum, linkNum) from a CAIDA as-rel file."""
    rel = {}
    ASes = set()
    links = 0

    with open(ASRelFilePath, "r") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue

            x, y, r = (int(v) for v in line.split("|"))
            ASes.update((x, y))
            links += 1

            if r == -1:  # x is a provider of y
                rel[(x, y)] = "customer"
                rel[(y, x)] = "provider"
            else:
                rel[(x, y)] = rel[(y, x)] = "peer"

    return rel, len(ASes), links


def parse_routes(stdout):
    """Return the 'show routes' blocks in order: [(ASN, prefix, {ASPath: localPref})]."""
    blocks = []

    for line in stdout.splitlines():
        line = line.strip()
        header = ROUTES_HEADER.match(line)
        if header:
            blocks.append((int(header.group(1)), header.group(2), {}))
            continue

        route = ROUTE_LINE.match(line)
        if route:
            ASPath = tuple(int(a) for a in route.group(4).split())
            blocks[-1][2][ASPath] = int(route.group(3))

    return blocks


class ExampleTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = configparser.ConfigParser()
        cls.config.read(os.path.join(ROOT, "config.ini"))
        cls.ASRelFilePath = os.path.join(ROOT, cls.config["Path"]["ASRelFilePath"])
        cls.rel, cls.ASNum, cls.linkNum = load_relationships(cls.ASRelFilePath)

    def run_simulator(self, **paths):
        """Run Main.py with the repository config.ini, overriding [Path] entries."""
        config = configparser.ConfigParser()
        config.read_dict(self.config)
        config["Path"]["ASRelFilePath"] = self.ASRelFilePath
        for key, value in paths.items():
            config["Path"][key] = os.path.join(ROOT, value)

        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "config.ini"), "w") as f:
                config.write(f)

            result = subprocess.run(
                [sys.executable, "-u", os.path.join(ROOT, "Main.py")],
                cwd=tmp, capture_output=True, text=True, timeout=900,
            )

        self.assertEqual(result.returncode, 0, msg=result.stdout[-2000:] + result.stderr[-4000:])
        self.assertIn(f"Loaded {self.ASNum} ASes, {self.linkNum} links", result.stdout)
        self.assertEqual(result.stdout.count("Simulation start"), result.stdout.count("Simulation complete"))
        return result.stdout

    def announcements(self, descriptionFilePath):
        announced = {}
        with open(os.path.join(ROOT, descriptionFilePath), "r") as f:
            for line in f:
                m = re.match(r"AS (\d+) announce (\S+);", line.strip())
                if m:
                    announced.setdefault(m.group(2), set()).add(int(m.group(1)))
        return announced

    def assertValidRoute(self, ASN, prefix, ASPath, localPref, origins, overrides=None):
        where = f"AS {ASN} route {prefix} ASPath={ASPath}"
        self.assertTrue(ASPath, where)
        self.assertNotIn(ASN, ASPath, f"loop: {where}")
        self.assertEqual(len(set(ASPath)), len(ASPath), f"loop: {where}")
        self.assertIn(ASPath[-1], origins, f"unexpected origin: {where}")

        # Valley-free: from the origin towards ASN, uphill* then at most one peer link then downhill*
        chain = (ASN,) + ASPath
        state = 0
        for i in range(len(chain) - 1, 0, -1):
            sender, receiver = chain[i], chain[i - 1]
            role = self.rel.get((receiver, sender))
            self.assertIsNotNone(role, f"{sender} and {receiver} are not neighbours: {where}")

            if role == "customer":
                self.assertEqual(state, 0, f"not valley-free: {where}")
            elif role == "peer":
                self.assertEqual(state, 0, f"not valley-free: {where}")
                state = 1
            else:
                state = 2

        expected = (overrides or {}).get((ASN, ASPath[0]), DEFAULT_LOCAL_PREF[self.rel[(ASN, ASPath[0])]])
        self.assertEqual(localPref, expected, f"localPref: {where}")


class TestDescription1RoutingPolicy(ExampleTestCase):
    """description_1: 8 announcements, then 'filter in' local-pref 120 on AS 34549 from AS 3356."""

    def test_routing_policy_change(self):
        stdout = self.run_simulator(descriptionFilePath="description/description_1.txt")
        origins = self.announcements("description/description_1.txt")
        blocks = parse_routes(stdout)

        self.assertEqual([(b[0], b[1]) for b in blocks], [(34549, "29.214.0.0/16"), (58057, "29.214.0.0/16")] * 2)
        self.assertIn('AS 34549 peer AS 3356 filter in rule 0: match "prefix is 29.214.0.0/16", action "local-pref 120"', stdout)

        for i, (ASN, prefix, routes) in enumerate(blocks):
            self.assertTrue(routes, f"AS {ASN} has no routes to {prefix}")
            overrides = {(34549, 3356): 120} if i >= 2 else None
            for ASPath, localPref in routes.items():
                self.assertValidRoute(ASN, prefix, ASPath, localPref, origins[prefix], overrides)

        before34549, before58057, after34549, after58057 = (b[2] for b in blocks)

        # Before the change: direct peer route preferred over the provider route via 3356
        self.assertEqual(before34549[path(286)], 80)
        self.assertEqual(before34549[path(3356, 286)], 60)
        self.assertEqual(max(before34549, key=before34549.get), path(286))
        self.assertIn(path(34549, 286), before58057)

        # After the change: the route via 3356 wins and is re-announced to customer 58057
        self.assertEqual(after34549[path(3356, 286)], 120)
        self.assertEqual(max(after34549, key=after34549.get), path(3356, 286))
        self.assertIn(path(34549, 3356, 286), after58057)
        self.assertNotIn(path(34549, 286), after58057)

        # Nothing else changes in the RIB of AS 34549
        self.assertEqual(
            {k: v for k, v in before34549.items() if k[0] != 3356},
            {k: v for k, v in after34549.items() if k[0] != 3356},
        )


class TestDescription2ROV(ExampleTestCase):
    """description_2: AS 8309 hijacks the prefix of AS 52866, then four ASes enable ROV."""

    ROV_ASES = {20473, 52025, 6939, 6424}
    LEGITIMATE, ATTACKER = 52866, 8309

    def test_rov_filters_invalid_origin(self):
        stdout = self.run_simulator(
            descriptionFilePath="description/description_2.txt",
            invalidSetFilePath="data/Invalid-Set.txt",
        )
        origins = self.announcements("description/description_2.txt")
        blocks = parse_routes(stdout)

        self.assertIn("Loaded 1 Invalid-SET", stdout)
        self.assertEqual([b[0] for b in blocks], [28223, 28158, 28223, 28158, 268183])

        for ASN, prefix, routes in blocks:
            self.assertTrue(routes, f"AS {ASN} has no routes to {prefix}")
            for ASPath, localPref in routes.items():
                self.assertValidRoute(ASN, prefix, ASPath, localPref, origins[prefix])

        before, after = blocks[:2], blocks[2:]

        # Before ROV the hijack propagates through the future ROV ASes
        self.assertTrue(any(
            ASPath[-1] == self.ATTACKER and self.ROV_ASES & set(ASPath) for ASPath in before[0][2]
        ))

        # After ROV no invalid route crosses a ROV AS, and every AS reaches the legitimate origin
        for ASN, prefix, routes in after:
            for ASPath in routes:
                if ASPath[-1] == self.ATTACKER:
                    self.assertFalse(self.ROV_ASES & set(ASPath), f"AS {ASN}: invalid route {ASPath} crosses a ROV AS")
            self.assertTrue(any(ASPath[-1] == self.LEGITIMATE for ASPath in routes), f"AS {ASN}")

        self.assertFalse(any(ASPath[-1] == self.ATTACKER for ASPath in after[0][2]))


class TestCompiledModules(unittest.TestCase):
    def test_import_all_modules(self):
        code = "import Main, Route, RouteTable, Message, Extension, AS, Topology, Processor, Scheduler"
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, msg=result.stderr)


if __name__ == "__main__":
    unittest.main()
