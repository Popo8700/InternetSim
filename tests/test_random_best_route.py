"""Tests of randomBestRoute (config.ini), the last tie-break of the best route.

Between routes equal in localPref, AS path length and origin, InternetSim prefers the peer with the lowest
ASN (randomBestRoute = false, also when absent). With randomBestRoute = true it prefers the peer that comes
first in a random order of the ASNs, drawn once per simulation from a seed (Route::tieBreakKey). The tests
compare the simulator with an independent copy of that order (tieBreakKey below), using the seed of each
run; the runs get a fixed --seed for the Python random module, so they are reproducible. They reuse the
infrastructure of tests/test_snapshots.py: the real simulator in separate processes, temporary snaptest_*
databases dropped at the end, the state compared through AS.dumpState.

    python -m unittest tests.test_random_best_route -v
"""

import os
import random
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_snapshots as base  # noqa: E402  (only the module: its test classes are not run twice)

P = base.P
MASK = 2**64 - 1


def tieBreakKey(seed, ASN):
    """Copy of Route::tieBreakKey, the first number of std::mt19937_64 started from seed ^ ASN, with the
    parameters of the C++ standard; seed None is the default mode."""
    if seed is None:
        return ASN
    # the state of the generator: only the words 0, 1 and 156 count for its first number
    x = [(seed ^ ASN) & MASK]
    for i in range(1, 157):
        x.append((6364136223846793005 * (x[-1] ^ (x[-1] >> 62)) + i) & MASK)
    y = (x[0] & 0xFFFFFFFF80000000) | (x[1] & 0x7FFFFFFF)
    z = x[156] ^ (y >> 1) ^ (0xB5026F5AA96619E9 if y & 1 else 0)
    z ^= (z >> 29) & 0x5555555555555555
    z ^= (z << 17) & 0x71D67FFFEDA60000
    z ^= (z << 37) & 0xFFF7EEE000000000
    return z ^ (z >> 43)


def winner(seed, peers):
    return min(peers, key=lambda peer: tieBreakKey(seed, peer))


def best(dump, ASN, prefix=P):
    """AS path of the best route of an entry of a dump ("" for an own route, None if there is none)."""
    line = base.entriesOf(dump).get(f"{ASN} {prefix}", "")
    result = re.search(r"\| best \([^)]*\) \[([0-9 ]*)\|", line)
    return result.group(1) if result else None


def state(dump):
    """{entry: (candidate routes as a set of (localPref, AS path), best AS path)}: a dump without the order of the candidates."""
    result = {}
    for key, line in base.entriesOf(dump).items():
        candidates = set()
        for preference, records in re.findall(r"\(\w+,(\d+):((?: \[[^\]]*\])*)\)", line.split(" | best")[0]):
            candidates |= {(int(preference), path) for path in re.findall(r"\[([0-9 ]*)\|", records)}
        result[key] = (candidates, best(dump, *key.split(" ")))
    return result


def bestPeer(dump, ASN, prefix=P):
    path = best(dump, ASN, prefix)
    return int(path.split(" ")[0]) if path else None


def seedOf(run):
    with open(os.path.join(run.dumps, "seed.txt"), encoding="utf-8") as f:
        text = f.read()
    return None if text == "None" else int(text)


# The fan topology: ORIGIN announces P to all its providers; every stub has k of them as providers, so it
# receives k routes equal in everything but the peer. The provider ASNs are consecutive, the hardest case
# for a hash.
ORIGIN = 64500
GROUPS = [2] * 150 + [3] * 150 + [5] * 100


def fanTopology():
    lines, stubs, provider = [], {}, 70000
    for n, k in enumerate(GROUPS):
        stub = 90000 + n
        stubs[stub] = list(range(provider, provider + k))
        for peer in stubs[stub]:
            lines += [f"{peer}|{ORIGIN}|-1", f"{peer}|{stub}|-1"]
        provider += k
    return "\n".join(lines) + "\n", stubs


FAN, STUBS = fanTopology()
ANNOUNCE = f"AS {ORIGIN} announce {P};\nSimulate;\n"

# A routing policy that changes nothing on 20 stubs (60 is already the localPref of the routes from a
# provider): InternetSim sends the routes of the 20 peers again, and the stubs choose again among the same candidates
REFRESH = "Change routing policy:\n" + "".join(
    f'AS {stub} peer AS {peers[0]}\nfilter in\nadd rule\nmatch "prefix is {P}"\naction "local-pref 60"\nend\nend\nend\n'
    for stub, peers in list(STUBS.items())[150:170]
) + "end;\n"

READS = "".join(f"AS {stub} show routes {P};\n" for stub in list(STUBS)[:3]) + "Simulate;\n"


class RandomBestRouteTestCase(base.SnapshotTestCase):
    topology = FAN

    @classmethod
    def scenario(cls):
        cls.write("topology.txt", cls.topology)
        cls.runs_ = {}
        cls.randomScenario()

    @classmethod
    def randomScenario(cls):
        pass

    @classmethod
    def execute(cls, name, setting, *args, seed=None, **kwargs):
        runner = ("--seed", str(seed)) if seed is not None else ()
        cls.runs_[name] = cls.simulate(*args, randomBestRoute=setting, runner=runner, **kwargs)
        return cls.runs_[name]


class TestTieBreak(RandomBestRouteTestCase):
    """The setting, the order it gives to equivalent peers, and its independence of the threads."""

    @classmethod
    def randomScenario(cls):
        announce = cls.write("announce.txt", ANNOUNCE)
        cls.execute("absent", None, description=announce)
        cls.execute("false", "false", description=announce)
        cls.execute("true", "true", description=announce, seed=1, threads=1)
        cls.execute("true, 8 threads", "true", description=announce, seed=1, threads=8)
        cls.execute("other seed", "true", description=announce, seed=2)
        cls.execute("reads", "true", description=cls.write("reads.txt", ANNOUNCE + READS + READS), seed=1)
        cls.execute("refresh", "true", description=cls.write("refresh.txt", ANNOUNCE + REFRESH + "Simulate;\n"), seed=1)
        cls.invalid = cls.simulate(description=announce, randomBestRoute="maybe", ok=False)

    def choices(self, name):
        dump = self.runs_[name].dump("final")
        return {stub: bestPeer(dump, stub) for stub in STUBS}

    def test_absent_or_false_is_the_lowest_ASN(self):
        for name in ("absent", "false"):
            self.assertIsNone(seedOf(self.runs_[name]))
            self.assertEqual(self.choices(name), {stub: min(peers) for stub, peers in STUBS.items()}, name)
        self.assertEqual(self.runs_["absent"].dump("final"), self.runs_["false"].dump("final"))

    def test_true_follows_the_random_order_of_the_seed(self):
        for name in ("true", "other seed"):
            seed = seedOf(self.runs_[name])
            self.assertIsNotNone(seed)
            self.assertEqual(self.choices(name), {stub: winner(seed, peers) for stub, peers in STUBS.items()}, name)

    def test_seeds_are_drawn_per_simulation(self):
        self.assertNotEqual(seedOf(self.runs_["true"]), seedOf(self.runs_["other seed"]))
        self.assertNotEqual(self.choices("true"), self.choices("other seed"))

    def test_every_equivalent_peer_wins_about_one_time_in_k(self):
        """In one run: the position of the winner among the k peers (in ASN order) of the stubs of each k."""
        choices = self.choices("true")
        for k in sorted(set(GROUPS)):
            stubs = [stub for stub, peers in STUBS.items() if len(peers) == k]
            wins = [0] * k
            for stub in stubs:
                wins[sorted(STUBS[stub]).index(choices[stub])] += 1
            expected = len(stubs) / k
            for position, n in enumerate(wins):
                self.assertTrue(0.5 * expected <= n <= 1.5 * expected, f"k={k}: {wins}")

    def test_same_choices_with_1_or_8_threads(self):
        self.assertEqual(seedOf(self.runs_["true"]), seedOf(self.runs_["true, 8 threads"]))
        self.assertEqual(self.runs_["true"].dump("final"), self.runs_["true, 8 threads"].dump("final"))

    def test_reading_or_receiving_the_same_routes_again_draws_nothing(self):
        """show routes, an empty Simulate; and a refresh that sends the same routes again leave every choice as it was."""
        for name in ("reads", "refresh"):
            self.assertEqual(seedOf(self.runs_[name]), seedOf(self.runs_["true"]))
            self.assertEqual(state(self.runs_[name].dump("final")), state(self.runs_["true"].dump("final")), name)
        self.assertEqual(self.runs_["reads"].dump("final"), self.runs_["true"].dump("final"))

    def test_invalid_value_is_an_error(self):
        self.assertIn("ValueError: Invalid randomBestRoute maybe: use true or false", self.invalid.output)


class TestOrder(unittest.TestCase):
    """The random order itself (the copy of Route::tieBreakKey, equal to the simulator's by TestTieBreak)."""

    def test_uniform_over_the_seeds(self):
        """Among k equivalent peers, each one wins in 1/k of the seeds (20,000 seeds, as Main draws them)."""
        seeds = [random.Random(n).getrandbits(63) for n in range(20000)]
        for peers in ([64501, 64502], [174, 3356, 6939], [1, 2, 3, 4, 5], list(range(70000, 70010))):
            wins = {peer: 0 for peer in peers}
            for seed in seeds:
                wins[winner(seed, peers)] += 1
            for peer, n in wins.items():
                self.assertAlmostEqual(n / len(seeds), 1 / len(peers), delta=0.015, msg=f"{peers}: {wins}")

    def test_a_strict_order(self):
        """No two of 100,000 ASNs get the same key, and the same ASN always gets the same one."""
        for seed in (0, 1, 2**62 + 12345):
            keys = [tieBreakKey(seed, ASN) for ASN in range(1, 100001)]
            self.assertEqual(len(set(keys)), len(keys))
            self.assertEqual(keys, [tieBreakKey(seed, ASN) for ASN in range(1, 100001)])


# Two gadgets per pair of stubs, where the two candidate routes differ in one criterion that comes before the peer:
#   localPref: STUB has a customer C and a provider V, both providers of ORIGIN: "C 64500" beats "V 64500"
#   path length: STUB has the providers A and B; A is a provider of ORIGIN, B of M, a provider of ORIGIN:
#   "A 64500" beats "B M 64500"
CRITERIA = {"localPref": [], "path length": []}


def criteriaTopology():
    lines = []
    for n in range(200):
        stub, better, worse = 80000 + 10 * n, 80000 + 10 * n + 1, 80000 + 10 * n + 2
        if n % 2 == 0:
            lines += [f"{stub}|{better}|-1", f"{better}|{ORIGIN}|-1", f"{worse}|{stub}|-1", f"{worse}|{ORIGIN}|-1"]
            CRITERIA["localPref"].append((stub, better, worse))
        else:
            middle = 80000 + 10 * n + 3
            lines += [f"{better}|{stub}|-1", f"{better}|{ORIGIN}|-1", f"{worse}|{stub}|-1", f"{worse}|{middle}|-1",
                      f"{middle}|{ORIGIN}|-1"]
            CRITERIA["path length"].append((stub, better, worse))
    return "\n".join(lines) + "\n"


class TestOtherCriteriaFirst(RandomBestRouteTestCase):
    """The random order is used only between equivalent routes: localPref and the AS path length come first."""

    topology = criteriaTopology()

    @classmethod
    def randomScenario(cls):
        cls.execute("true", "true", description=cls.write("announce.txt", ANNOUNCE), seed=3)

    def test_better_route_wins_whatever_the_order(self):
        dump = self.runs_["true"].dump("final")
        seed = seedOf(self.runs_["true"])
        for criterion, gadgets in CRITERIA.items():
            self.assertEqual([bestPeer(dump, stub) for stub, _, _ in gadgets], [better for _, better, _ in gadgets], criterion)
            # the order would have chosen the worse route in many of them
            self.assertGreater(sum(winner(seed, [better, worse]) == worse for _, better, worse in gadgets), 20, criterion)


# Changes of the candidate routes of STUB, whose providers A, B, C are the only providers of the origins
# OA and OA2 (two origins of A), OB and the attacker X, which is in the Invalid-Set of the tests: the ROV
# of STUB removes its route. Each step ends with Store;, so the runner dumps the state. The withdraw
# command is not used: after it InternetSim does not compute the best routes again (known anomaly).
A, B, C, STUB = 64521, 64522, 64519, 64520
OA, OA2, OB, X = 64531, 64530, 64532, 64510
UPDATES_TOPOLOGY = "".join(f"{x}|{y}|-1\n" for x, y in ((A, STUB), (B, STUB), (C, STUB), (A, OA), (A, OA2), (B, OB), (C, X)))
STEPS = [
    f"AS {OA} announce {P};\nSimulate;\nAS {OB} announce {P};\nSimulate;\nStore;\n",  # S0: STUB has A and B
    f"AS {X} announce {P};\nSimulate;\nStore;\n",                                     # S1: a new equivalent route, from C
    f"AS {OA2} announce {P};\nSimulate;\nStore;\n",                                   # S2: A may change its route (OA or OA2)
    f"Change non-BGP policy:\nAS {STUB} enable ROV\nend;\nStore;\n",                   # S3: ROV removes the route from C
]
SEEDS = [None, 1, 2, 3, 4, 5, 6, 7, 8]


def expected(seed):
    """{snapshot: (best AS path of A, best AS path of STUB, STUB still has the route from C)} after each step."""
    origin = winner(seed, [OA, OA2])

    def stub(peers, a):
        peer = winner(seed, peers)
        return f"{A} {a}" if peer == A else f"{B} {OB}" if peer == B else f"{C} {X}"

    return {
        "S0": (str(OA), stub([A, B], OA), False),
        "S1": (str(OA), stub([A, B, C], OA), True),
        "S2": (str(origin), stub([A, B, C], origin), True),
        # ROV removes the route from C only if it is the best one (it checks the origin of the best route),
        # then STUB chooses again among A and B
        "S3": (str(origin), stub([A, B], origin), winner(seed, [A, B, C]) != C),
    }


class TestUpdates(RandomBestRouteTestCase):
    """New, changed and removed candidates: STUB keeps the first one in the order among those it has."""

    topology = UPDATES_TOPOLOGY

    @classmethod
    def randomScenario(cls):
        description = cls.write("steps.txt", "".join(STEPS))
        for seed in SEEDS:
            cls.execute(seed, "false" if seed is None else "true", "--snapshot-db", cls.newDatabase(), "--description", description,
                        seed=seed, invalidSet=True)

    def test_every_step_follows_the_order(self):
        for seed in SEEDS:
            run = self.runs_[seed]
            for snapshot, state in expected(seedOf(run)).items():
                dump = run.dump(snapshot)
                actual = (best(dump, A), best(dump, STUB), f"[{C} {X}|" in base.entriesOf(dump)[f"{STUB} {P}"].split(" | best")[0])
                self.assertEqual(actual, state, f"--seed {seed}, {snapshot}")

    def test_the_steps_cover_the_cases(self):
        """Across the runs: the route removed by ROV was the best one, or not; the changed route of A was the best one."""
        seeds = [seedOf(self.runs_[seed]) for seed in SEEDS]
        self.assertTrue(any(winner(seed, [A, B, C]) == C for seed in seeds))
        self.assertTrue(any(winner(seed, [A, B, C]) != C for seed in seeds))
        self.assertTrue(any(winner(seed, [A, B, C]) == A and winner(seed, [OA, OA2]) == OA2 for seed in seeds))


class TestSnapshots(RandomBestRouteTestCase):
    """The order of a simulation is saved with its first snapshot and used again by every restore."""

    topology = UPDATES_TOPOLOGY

    @classmethod
    def randomScenario(cls):
        first, rest = "".join(STEPS[:2]), "".join(STEPS[2:])
        cls.first, cls.rest = cls.write("first.txt", first), cls.write("rest.txt", rest)
        cls.db = cls.newDatabase()
        cls.execute("created", "true", "--snapshot-db", cls.db, "--description", cls.first, seed=1, invalidSet=True)
        cls.execute("resumed", "true", "--snapshot-db", cls.db, "--snapshot-id", "S1", "--description", cls.rest, seed=2, invalidSet=True)
        cls.execute("whole", "true", "--snapshot-db", cls.newDatabase(), "--description", cls.write("whole.txt", first + rest),
                    seed=1, invalidSet=True)
        cls.defaultDb = cls.newDatabase()
        cls.execute("default", "false", "--snapshot-db", cls.defaultDb, "--description", cls.first, invalidSet=True)
        cls.toTrue = cls.simulate("--snapshot-db", cls.defaultDb, "--snapshot-id", "S0", "--description", cls.rest,
                                  randomBestRoute="true", invalidSet=True, ok=False)
        cls.toFalse = cls.simulate("--snapshot-db", cls.db, "--snapshot-id", "S0", "--description", cls.rest,
                                   randomBestRoute="false", invalidSet=True, ok=False)

    def test_first_snapshot_saves_the_seed(self):
        root = self.snapshots(self.db)["S0"]
        self.assertEqual(root["randomBestRouteSeed"], seedOf(self.runs_["created"]))
        self.assertNotIn("randomBestRouteSeed", self.snapshots(self.db)["S1"])

    def test_default_mode_keeps_the_format(self):
        self.assertNotIn("randomBestRouteSeed", self.snapshots(self.defaultDb)["S0"])

    def test_restore_keeps_the_saved_best_routes_and_the_order(self):
        resumed = self.runs_["resumed"]
        self.assertEqual(resumed.dump("restored"), self.runs_["created"].dump("S1"))
        self.assertEqual(seedOf(resumed), seedOf(self.runs_["created"]))  # not the one drawn for --seed 2

    def test_resumed_simulation_equals_the_uninterrupted_one(self):
        self.assertEqual(self.runs_["resumed"].dump("final"), self.runs_["whole"].dump("final"))

    def test_mode_of_the_simulation_cannot_change(self):
        self.assertIn("randomBestRoute must be false in config.ini, as in the simulation", self.toTrue.output)
        self.assertIn("randomBestRoute must be true in config.ini, as in the simulation", self.toFalse.output)


if __name__ == "__main__":
    unittest.main()
