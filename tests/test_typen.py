"""End-to-end tests of the Type-N announcements.

"Prepend with [s1, ..., sN], AS H announce P;" makes H announce P to its neighbors with the fake
AS path "H s1 ... sN" (sN is the apparent origin); the rest is the normal propagation of the engine.
The tests reuse the infrastructure of tests/test_snapshots.py: the real simulator in separate
processes (tests/snapshot_runner.py), temporary snaptest_* databases dropped at the end, the
state compared through AS.dumpState. Most tests use the didactic topology plus 64502:

    64500 (legitimate origin of P) --peer-- 64501 --provider of-- 64510 (attacker)
                                              +-----provider of-- 64502

    python -m unittest tests.test_typen -v
"""

import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_snapshots as base  # noqa: E402  (only the module: its test classes are not run twice)

P, Q, R = base.P, base.Q, base.R

TOPOLOGY = base.TOPOLOGY + "64501|64502|-1\n"

LEGITIMATE = f"AS 64500 announce {P};\nSimulate;\n"
TYPE_1 = f"Prepend with [64500], AS 64510 announce {P};\nSimulate;\n"
TYPE_2 = f"Prepend with [64502, 64500], AS 64510 announce {P};\nSimulate;\n"     # 64502 is not a neighbor of 64510
NEIGHBOR_IN_SUFFIX = f"Prepend with [64501, 64500], AS 64510 announce {P};\nSimulate;\n"
TYPE_0 = f"AS 64510 announce {P};\nSimulate;\n"
ENABLE_ROV = "Change non-BGP policy:\nAS 64501 enable ROV\nend;\n"


def entry(dump, ASN, prefix=P):
    """({AS path: local preference} of the candidate routes, best AS path) of an entry of a dump;
    ({}, None) if the AS has no entry for the prefix. The own route of an origin has the path ""."""
    line = base.entriesOf(dump).get(f"{ASN} {prefix}")
    candidates, best = {}, None

    for part in (line or "").split(" | "):
        if part.startswith("table "):
            for _, preference, records in re.findall(r"\((\w+),(\d+):((?: \[[^\]]*\])*)\)", part):
                for path in re.findall(r"\[([0-9 ]*)\|", records):
                    candidates[path] = int(preference)
        elif part.startswith("best "):
            best = re.search(r"\[([0-9 ]*)\|", part).group(1)

    return candidates, best


def allPaths(dump):
    """Every AS path in the tables of a dump."""
    return [path for key in base.entriesOf(dump) for path in entry(dump, *key.split(" "))[0]]


class TypeNTestCase(base.SnapshotTestCase):
    """The snapshot test infrastructure with the topology of these tests."""

    topology = TOPOLOGY

    @classmethod
    def scenario(cls):
        cls.write("topology.txt", cls.topology)
        cls.typeNScenario()

    @classmethod
    def typeNScenario(cls):
        pass


class TestTypeNCommand(TypeNTestCase):
    """Syntax and validation: a valid command is one announcement, an invalid one stops the description
    with a Python error that names the line (no Cython crash, nothing simulated afterwards)."""

    ERRORS = {
        "empty suffix": (f"Prepend with [], AS 64510 announce {P};", "ValueError: Line 3: the suffix of the Type-N announcement is empty"),
        "blank suffix": (f"Prepend with [ ], AS 64510 announce {P};", "ValueError: Line 3: the suffix of the Type-N announcement is empty"),
        "unknown AS in the suffix": (f"Prepend with [64999, 64500], AS 64510 announce {P};",
                                     "ValueError: Line 3: invalid AS number: 64999 (the suffix contains an AS that is not in the topology)"),
        "unknown attacker": (f"Prepend with [64500], AS 64999 announce {P};",
                             "ValueError: Line 3: invalid AS number: 64999 (the attacker is not in the topology)"),
        "attacker in the suffix": (f"Prepend with [64500, 64510], AS 64510 announce {P};",
                                   "ValueError: Line 3: the attacker AS 64510 cannot be in its own suffix"),
        "not an AS number": (f"Prepend with [64500, AS64501], AS 64510 announce {P};",
                             "ValueError: Line 3: invalid AS number 'AS64501' in the suffix"),
        "empty item": (f"Prepend with [64502,, 64500], AS 64510 announce {P};", "ValueError: Line 3: invalid AS number '' in the suffix"),
        "missing comma": (f"Prepend with [64500] AS 64510 announce {P};", "SyntaxError: Invalid command at line 3"),
        "missing brackets": (f"Prepend with 64500, AS 64510 announce {P};", "SyntaxError: Invalid command at line 3"),
        "missing semicolon": (f"Prepend with [64500], AS 64510 announce {P}", "SyntaxError: Invalid command at line 3"),
    }

    @classmethod
    def typeNScenario(cls):
        cls.normal = cls.reference(LEGITIMATE)
        cls.type1 = cls.reference(LEGITIMATE + TYPE_1)
        cls.spaced = cls.reference(LEGITIMATE + f"Prepend with [ 64502 ,64500 ], AS 64510 announce {P};\nSimulate;\n")
        cls.errors = {
            name: cls.simulate(description=cls.write(f"error{i}.txt", LEGITIMATE + line + "\nSimulate;\n"), ok=False)
            for i, (name, (line, _)) in enumerate(cls.ERRORS.items())
        }

    def test_normal_announcement_is_unchanged(self):
        self.assertEqual(entry(self.normal, 64501), ({"64500": 80}, "64500"))
        self.assertEqual(entry(self.normal, 64510), ({"64501 64500": 60}, "64501 64500"))
        self.assertEqual(entry(self.normal, 64502), ({"64501 64500": 60}, "64501 64500"))
        self.assertEqual(entry(self.normal, 64500), ({"": 100}, ""))

    def test_single_as_suffix(self):
        self.assertIn("64510 64500", entry(self.type1, 64501)[0])

    def test_several_as_suffix_with_spaces(self):
        self.assertIn("64510 64502 64500", entry(self.spaced, 64501)[0])

    def test_one_line_is_one_announcement(self):
        # the line is not also read as "AS 64510 announce P;": no route has 64510 as its origin
        self.assertFalse([path for path in allPaths(self.type1) if path.endswith("64510")])
        self.assertEqual(entry(self.type1, 64510), ({"": 100}, ""))  # the attacker keeps its own origin route

    def test_invalid_commands_are_clear_errors(self):
        for name, (line, message) in self.ERRORS.items():
            with self.subTest(name):
                run = self.errors[name]
                self.assertIn(message, run.output)
                self.assertEqual(run.output.count("Simulation start"), 1)  # only the legitimate step ran
                self.assertFalse(os.path.exists(os.path.join(run.dumps, "final.txt")))


class TestTypeNPropagation(TypeNTestCase):
    """Only the first AS path changes: loops, preferences and propagation are the normal ones."""

    @classmethod
    def typeNScenario(cls):
        cls.type1 = cls.reference(LEGITIMATE + TYPE_1)
        cls.type2 = cls.reference(LEGITIMATE + TYPE_2)
        cls.neighborInSuffix = cls.reference(LEGITIMATE + NEIGHBOR_IN_SUFFIX)

        offloadingDB = cls.newDatabase("internetsim_test_")
        description = cls.write("offloading.txt", LEGITIMATE + TYPE_1)
        cls.offloading = cls.simulate(description=description, batchSize=10,
                                      env=dict(os.environ, INTERNETSIM_MONGO_DB=offloadingDB)).dump("final")

    def test_neighbors_receive_the_whole_fake_path(self):
        self.assertEqual(entry(self.type1, 64501)[0]["64510 64500"], 100)          # from a customer
        self.assertEqual(entry(self.type2, 64501)[0]["64510 64502 64500"], 100)

    def test_legitimate_and_fake_routes_are_both_candidates(self):
        self.assertEqual(entry(self.type1, 64501), ({"64510 64500": 100, "64500": 80}, "64510 64500"))
        self.assertEqual(entry(self.type2, 64501), ({"64510 64502 64500": 100, "64500": 80}, "64510 64502 64500"))

    def test_intermediate_as_adopts_and_propagates_the_better_fake_route(self):
        # 64501 prefers its customer (100) to its peer (80) and exports the new best to its other customer
        self.assertEqual(entry(self.type1, 64502), ({"64501 64510 64500": 60}, "64501 64510 64500"))

    def test_ases_of_the_suffix_discard_it_by_loop_detection(self):
        # 64500 receives "64501 64510 64500" from its peer 64501 and keeps only its own route
        self.assertEqual(entry(self.type1, 64500), ({"": 100}, ""))
        # 64502 receives "64501 64510 64502 64500": the announcement replaces the previous one of 64501 and is
        # discarded, so 64502 is left without routes to P (64501 was its only neighbor)
        self.assertEqual(entry(self.type2, 64502), ({}, None))
        self.assertEqual(entry(self.type2, 64500), ({"": 100}, ""))

    def test_neighbor_in_the_suffix_discards_it_immediately(self):
        self.assertEqual(entry(self.neighborInSuffix, 64501), ({"64500": 80}, "64500"))
        self.assertEqual(entry(self.neighborInSuffix, 64502), ({"64501 64500": 60}, "64501 64500"))
        self.assertEqual(entry(self.neighborInSuffix, 64510), ({"": 100, "64501 64500": 60}, ""))

    def test_offloading_mode_takes_the_same_path(self):
        # batchSize 10 with a single prefix: offloading mode, but nothing leaves the memory
        self.assertEqual(self.offloading, self.type1)


class TestTypeNAndROV(TypeNTestCase):
    """ROV checks the last AS of the path: a Type-N keeps the authorized origin 64500 and passes the ROV of
    64501, a Type-0 of the same attacker (64510 P is in the invalid set) does not."""

    @classmethod
    def typeNScenario(cls):
        cls.typeN = cls.reference(LEGITIMATE + ENABLE_ROV + TYPE_1, invalidSet=True)
        cls.type0 = cls.reference(LEGITIMATE + ENABLE_ROV + TYPE_0, invalidSet=True)
        cls.type0WithoutROV = cls.reference(LEGITIMATE + TYPE_0, invalidSet=True)

    def test_type_n_passes_rov(self):
        self.assertEqual(entry(self.typeN, 64501), ({"64510 64500": 100, "64500": 80}, "64510 64500"))
        self.assertEqual(entry(self.typeN, 64502)[1], "64501 64510 64500")

    def test_type_0_of_the_same_attacker_is_rejected(self):
        self.assertEqual(entry(self.type0, 64501), ({"64500": 80}, "64500"))
        self.assertEqual(entry(self.type0, 64502)[1], "64501 64500")

    def test_without_rov_the_type_0_is_accepted(self):
        self.assertEqual(entry(self.type0WithoutROV, 64501)[1], "64510")


class TestTypeNThreads(TypeNTestCase):
    """Three prefixes attacked in the same step (one announcement per prefix, as required by the known
    anomaly C1): the result is the same with 1 and 8 threads, and the same as one attack per step."""

    LEGITIMATE_3 = f"AS 64500 announce {P};\nAS 64500 announce {Q};\nAS 64500 announce {R};\nSimulate;\n"
    ATTACKS = [
        f"Prepend with [64500], AS 64510 announce {P};\n",
        f"Prepend with [64502, 64500], AS 64510 announce {Q};\n",
        f"AS 64510 announce {R};\n",
    ]

    @classmethod
    def typeNScenario(cls):
        parallel = cls.write("parallel.txt", cls.LEGITIMATE_3 + "".join(cls.ATTACKS) + "Simulate;\n")
        sequential = cls.write("sequential.txt", cls.LEGITIMATE_3 + "".join(a + "Simulate;\n" for a in cls.ATTACKS))

        cls.oneThread = cls.simulate(description=parallel, threads=1).dump("final")
        cls.eightThreads = [cls.simulate(description=parallel, threads=8).dump("final") for _ in range(2)]
        cls.oneStepEach = cls.simulate(description=sequential, threads=8).dump("final")

    def test_same_result_with_one_and_more_threads(self):
        for dump in self.eightThreads:
            self.assertEqual(dump, self.oneThread)

    def test_parallel_step_equals_one_attack_per_step(self):
        self.assertEqual(self.oneStepEach, self.oneThread)

    def test_each_prefix_has_its_attack(self):
        self.assertEqual(entry(self.oneThread, 64501, P)[1], "64510 64500")
        self.assertEqual(entry(self.oneThread, 64501, Q)[1], "64510 64502 64500")
        self.assertEqual(entry(self.oneThread, 64501, R)[1], "64510")


class TestTypeNSnapshots(TypeNTestCase):
    """The reference example on the didactic topology: S0 before the attack, S1 after it, S1 restored,
    an alternative attack (Type-0) from S0 and the original description continued from S0."""

    topology = base.TOPOLOGY

    EXAMPLE = (f"AS 64500 announce {P};\nSimulate;\n\nStore;\n\n"
               f"Prepend with [64500], AS 64510 announce {P};\nSimulate;\n\n"
               f"AS 64501 show routes {P};\nStore;\n")

    @classmethod
    def typeNScenario(cls):
        cls.db = cls.newDatabase()
        cls.first = cls.simulate("--snapshot-db", cls.db, description=cls.write("example.txt", cls.EXAMPLE))
        cls.restoredS1 = cls.simulate("--snapshot-db", cls.db, "--snapshot-id", "S1", "--description", "nothing.txt")
        cls.alternative = cls.simulate("--snapshot-db", cls.db, "--snapshot-id", "S0", "--description",
                                       cls.write("type0.txt", TYPE_0 + "Store;\n"))
        cls.continued = cls.simulate("--snapshot-db", cls.db, "--snapshot-id", "S0")  # the Type-N again, then S3

        cls.references = {
            "S0": cls.reference(LEGITIMATE),
            "S1": cls.reference(LEGITIMATE + TYPE_1),
            "S2": cls.reference(LEGITIMATE + TYPE_0),
        }

    def test_reference_example(self):
        s0, s1 = self.first.dump("S0"), self.first.dump("S1")
        self.assertEqual(entry(s0, 64501), ({"64500": 80}, "64500"))
        self.assertEqual(entry(s1, 64501), ({"64510 64500": 100, "64500": 80}, "64510 64500"))
        self.assertEqual(entry(s1, 64500), ({"": 100}, ""))       # its own path came back: discarded
        self.assertIn("localPref=100, ASPath=64510 64500", self.first.output)  # AS 64501 show routes

    def test_snapshots_before_and_after_the_attack(self):
        snapshots = self.snapshots(self.db)
        self.assertEqual((snapshots["S0"]["type"], snapshots["S0"]["parentId"]), ("checkpoint", None))

        # the attack changes 64501 (new best) and 64510 (the route of 64501 now contains 64510: discarded);
        # 2 changed entries of 3 exceed half of the entries, so S1 is a checkpoint by the normal rule
        before, after = base.entriesOf(self.first.dump("S0")), base.entriesOf(self.first.dump("S1"))
        changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
        self.assertEqual(changed, {f"64501 {P}", f"64510 {P}"})
        self.assertEqual((snapshots["S1"]["type"], snapshots["S1"]["parentId"], snapshots["S1"]["entries"]), ("checkpoint", "S0", 3))

        for snapshotId in ("S0", "S1"):
            self.assertEqual(self.rebuild(self.db, snapshotId), self.first.dump(snapshotId))

    def test_restored_attack_equals_the_uninterrupted_simulation(self):
        self.assertEqual(self.restoredS1.dump("restored"), self.first.dump("S1"))
        self.assertEqual(self.first.dump("S1"), self.references["S1"])

    def test_alternative_attack_from_the_state_before(self):
        snapshots = self.snapshots(self.db)
        self.assertEqual((snapshots["S2"]["parentId"], snapshots["S3"]["parentId"]), ("S0", "S0"))
        self.assertEqual(self.alternative.dump("S2"), self.references["S2"])
        self.assertEqual(self.rebuild(self.db, "S2"), self.alternative.dump("S2"))
        self.assertEqual(self.continued.dump("S3"), self.first.dump("S1"))  # the Type-N repeated from S0

    def test_snapshot_format_is_unchanged(self):
        self.assertEqual(set(self.client[self.db].list_collection_names()), {"rib", "snapshots"})
        for document in self.client[self.db]["rib"].find():
            self.assertLessEqual(set(document), {"_id", "s", "a", "p", "r", "b", "u", "x"})
        for snapshot in self.snapshots(self.db).values():
            self.assertLessEqual(set(snapshot), {"_id", "parentId", "type", "status", "description", "config",
                                                 "inputs", "docs", "entries"})


if __name__ == "__main__":
    unittest.main()
