"""Tests of the withdrawals (anomaly A1, corrected).

A withdrawal has two phases, as in the paper (delete event, pp. 206-207) and as for ROV. In the first one
the W messages remove, in every AS, the routes that depended on the withdrawn one. When it is complete for
all the tasks, the second one starts (Engine.updateBestRoutes): the ASes that lost their best route choose
it again among the candidates left and announce it (U messages), or notify their neighbors (T messages).

Every test checks the state AS by AS and compares it with a fresh simulation in which the withdrawn origins
never announced the prefix: with the customer/peer/provider relationships the stable state is unique, so
the two must have the same candidates and the same best routes, and no needUpdateBest flag may be left.
The tests reuse the infrastructure of tests/test_snapshots.py: the real simulator in separate processes,
temporary snaptest_* databases dropped at the end, the state compared through AS.dumpState.

    python -m unittest tests.test_withdrawals -v
"""

import os
import random
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_snapshots as base  # noqa: E402  (only the module: its test classes are not run twice)
from test_random_best_route import seedOf, winner  # noqa: E402

P = base.P

# The main topology ("x|y|-1": x is a provider of y; "x|y|0": peers). R = 64502 receives P from three origins:
#
#   64500 (origin) --customer of-- 64510 --customer of-- 64502   route A "64510 64500", localPref 100
#   64520 (origin) --customer of-- 64501 --peer of------ 64502   route B "64501 64520", localPref 80
#   64530 (origin) --customer of-- 64504 --provider of-- 64502   route C "64504 64530", localPref 60
#
# and 64503, its customer, and 64505, customer of 64503, are downstream of it.
T = "64510|64500|-1\n64502|64510|-1\n64501|64520|-1\n64502|64501|0\n64502|64503|-1\n64504|64502|-1\n64503|64505|-1\n64504|64530|-1\n"
R, A, B, C = 64502, "64510 64500", "64501 64520", "64504 64530"

# 64502 receives a U message from its peer 64501, but its new best route is the customer route from 64511:
# it must be exported with the rules of a customer route, so the provider 64504 receives it
U_OTHER = ("64501|64500|-1\n64510|64500|-1\n64502|64510|-1\n64502|64501|0\n64502|64511|-1\n64511|64521|-1\n"
           "64521|64520|-1\n64501|64520|-1\n64504|64502|-1\n")

# 64502 receives a U message from its provider 64501, its new best route: the provider 64504, which had the
# old customer route, must not receive it and must not keep the old one
U_NOT_EXPORTED = "64501|64500|-1\n64510|64500|-1\n64502|64510|-1\n64501|64502|-1\n64501|64521|-1\n64521|64520|-1\n64504|64502|-1\n"

# The origin 64500 has also the route of its peer 64501 to the other origin 64520 of P
ORIGIN_ALTERNATIVE = "64500|64501|0\n64501|64520|-1\n64500|64503|-1\n"

# Three equivalent routes at 64502 (customer, AS path of two ASes), one per origin: the tie-break decides
EQUIVALENT = ("64502|64541|-1\n64502|64542|-1\n64502|64543|-1\n64541|64551|-1\n64542|64552|-1\n64543|64553|-1\n"
              "64502|64503|-1\n64504|64502|-1\n")


def announce(*origins):
    return "".join(f"AS {origin} announce {P};\nSimulate;\n" for origin in origins)


def withdraw(origin):
    return f"AS {origin} withdraw {P};\nSimulate;\n"


def state(dump):
    """{(ASN, prefix): (candidates {(localPref, AS path)}, AS path of the best route or None, needUpdateBest)}."""
    result = {}
    for line in dump.splitlines():
        if not line:
            continue
        ASN, prefix = line.split(" ")[:2]
        table = line.split(" | best")[0].split(" | no best")[0]
        candidates = set()
        for preference, records in re.findall(r"\(\w+,(\d+):((?: \[[^\]]*\])*)\)", table):
            candidates |= {(int(preference), path) for path in re.findall(r"\[([0-9 ]*)\|", records)}
        best = re.search(r"\| best \([^)]*\) \[([0-9 ]*)\|", line)
        result[(int(ASN), prefix)] = (candidates, best.group(1) if best else None, "needUpdateBest" in line)
    return result


def relationships(topology):
    """{(x, y): role of y seen from x}."""
    rel = {}
    for line in topology.split():
        x, y, r = (int(v) for v in line.split("|"))
        if r == -1:
            rel[(x, y)], rel[(y, x)] = "customer", "provider"
        else:
            rel[(x, y)] = rel[(y, x)] = "peer"
    return rel


def valleyFree(rel, ASN, path):
    """The route went from the origin (last AS of the path) to ASN along existing links, without loops,
    uphill (customer to provider), across at most one peer link, then downhill."""
    if path == "":
        return True
    hops = [int(a) for a in path.split(" ")][::-1] + [ASN]
    if len(set(hops)) != len(hops):
        return False
    downhill = False
    for u, v in zip(hops, hops[1:]):
        role = rel.get((u, v))
        if role is None or (role in ("provider", "peer") and downhill):
            return False
        downhill = downhill or role in ("peer", "customer")
    return True


def tieBreakSeed(seed):
    """The seed of the random order that Main draws after random.seed(seed) (snapshot_runner --seed)."""
    return None if seed is None else random.Random(seed).getrandbits(63)


class WithdrawalTestCase(base.SnapshotTestCase):
    @classmethod
    def steps(cls, topology, steps, *args, **kwargs):
        """Runs the steps, each followed by Store; (dumps S0, S1, ...), in a new snapshot database."""
        cls.write("topology.txt", topology)
        description = cls.write(f"steps{cls.runs + 1}.txt", "".join(step + "Store;\n" for step in steps))
        return cls.simulate("--snapshot-db", cls.newDatabase(), "--description", description, *args, **kwargs)

    @classmethod
    def fresh(cls, topology, origins, **kwargs):
        """Final state of a simulation in which only these origins announce P, in this order."""
        if not origins:
            return ""
        cls.write("topology.txt", topology)
        return cls.simulate(description=cls.write(f"fresh{cls.runs + 1}.txt", announce(*origins)), **kwargs).dump("final")

    def assertConverged(self, dump, topology, reference=None):
        """No flag left, every best route is one of the candidates, every route is valley-free; equal to the reference."""
        rel = relationships(topology)
        for (ASN, prefix), (candidates, best, flag) in state(dump).items():
            self.assertFalse(flag, f"needUpdateBest left on AS {ASN}")
            if best is not None:
                self.assertIn(best, {path for _, path in candidates}, f"obsolete best route of AS {ASN}")
            for _, path in candidates:
                self.assertTrue(valleyFree(rel, ASN, path), f"AS {ASN} has the route {path!r}, not valley-free")
        if reference is not None:
            self.assertEqual(state(dump), state(reference))

    def entry(self, dump, ASN):
        return state(dump).get((ASN, P), (set(), None, False))


class TestWithdrawNotBest(WithdrawalTestCase):
    """Test 1. R has A (best) and B; the origin of B withdraws: R removes B and keeps A, nothing else changes."""

    @classmethod
    def scenario(cls):
        cls.run_ = cls.steps(T, [announce(64500, 64520), withdraw(64520)])
        cls.reference = cls.fresh(T, [64500])

    def test_only_the_route_of_that_neighbor_is_removed(self):
        before, after = self.entry(self.run_.dump("S0"), R), self.entry(self.run_.dump("S1"), R)
        self.assertEqual(before[:2], ({(100, A), (80, B)}, A))
        self.assertEqual(after[:2], ({(100, A)}, A))

    def test_no_propagation_beyond_the_receiver(self):
        before, after = base.entriesOf(self.run_.dump("S0")), base.entriesOf(self.run_.dump("S1"))
        for ASN in (64503, 64505, 64504, 64510, 64500):
            self.assertEqual(after[f"{ASN} {P}"], before[f"{ASN} {P}"], ASN)

    def test_state_equals_a_simulation_without_the_route(self):
        self.assertConverged(self.run_.dump("S1"), T, self.reference)


class TestWithdrawBest(WithdrawalTestCase):
    """Tests 2 and 3. R has A (best) and B; the origin of A withdraws (S1): R chooses B and announces it to the
    neighbors allowed to receive it. Then the origin of B withdraws too (S2): no route is left anywhere.
    Also with 1 and 8 threads, which must give the same states."""

    @classmethod
    def scenario(cls):
        steps = [announce(64500, 64520), withdraw(64500), withdraw(64520)]
        cls.run_ = cls.steps(T, steps)
        cls.oneThread = cls.steps(T, steps, threads=1)
        cls.eightThreads = cls.steps(T, steps, threads=8)
        cls.reference = cls.fresh(T, [64520])

    def test_the_alternative_becomes_the_best_route(self):
        self.assertEqual(self.entry(self.run_.dump("S0"), R)[:2], ({(100, A), (80, B)}, A))
        self.assertEqual(self.entry(self.run_.dump("S1"), R)[:2], ({(80, B)}, B))

    def test_the_downstream_ases_receive_the_new_best_route(self):
        s1 = self.run_.dump("S1")
        self.assertEqual(self.entry(s1, 64503)[:2], ({(60, "64502 64501 64520")}, "64502 64501 64520"))
        self.assertEqual(self.entry(s1, 64505)[:2], ({(60, "64503 64502 64501 64520")}, "64503 64502 64501 64520"))
        self.assertEqual(self.entry(s1, 64510)[:2], ({(60, "64502 64501 64520")}, "64502 64501 64520"))
        self.assertEqual(self.entry(s1, 64500)[:2], ({(60, "64510 64502 64501 64520")}, "64510 64502 64501 64520"))

    def test_no_route_of_the_withdrawn_origin_is_left(self):
        for candidates, best, _ in state(self.run_.dump("S1")).values():
            for path in {path for _, path in candidates} | {best}:
                self.assertFalse((path or "").endswith("64500"), path)

    def test_state_equals_a_simulation_without_the_route(self):
        self.assertConverged(self.run_.dump("S1"), T, self.reference)

    def test_without_alternatives_the_prefix_disappears(self):
        """Test 3: the best route of R was its only route; R and the ASes downstream remove it."""
        self.assertIn(f"{R} {P}", base.entriesOf(self.run_.dump("S1")))
        self.assertEqual(self.run_.dump("S2"), "")

    def test_threads_give_the_same_states(self):
        for name in ("S0", "S1", "S2"):
            self.assertEqual(self.oneThread.dump(name), self.run_.dump(name), name)
            self.assertEqual(self.eightThreads.dump(name), self.run_.dump(name), name)


class TestWithdrawOrigin(WithdrawalTestCase):
    """Test 4: AS 64500 withdraw P; for a prefix it originates. Alone: the prefix disappears from all the ASes.
    With another origin (64520): 64500 drops its own route, uses the other one and announces it to its customer."""

    @classmethod
    def scenario(cls):
        cls.alone = cls.steps(T, [announce(64500), withdraw(64500)])
        cls.moas = cls.steps(ORIGIN_ALTERNATIVE, [announce(64500, 64520), withdraw(64500)])
        cls.reference = cls.fresh(ORIGIN_ALTERNATIVE, [64520])

    def test_the_only_origin_withdraws(self):
        s0 = state(self.alone.dump("S0"))
        self.assertEqual(s0[(64500, P)][:2], ({(100, "")}, ""))  # its own route
        self.assertEqual(len(s0), 9)  # all the ASes of the topology
        self.assertEqual(self.alone.dump("S1"), "")

    def test_the_origin_keeps_the_other_origin(self):
        s0, s1 = self.moas.dump("S0"), self.moas.dump("S1")
        self.assertEqual(self.entry(s0, 64500)[:2], ({(100, ""), (80, "64501 64520")}, ""))
        self.assertEqual(self.entry(s1, 64500)[:2], ({(80, "64501 64520")}, "64501 64520"))
        self.assertEqual(self.entry(s0, 64503)[1], "64500")
        self.assertEqual(self.entry(s1, 64503)[1], "64500 64501 64520")
        self.assertConverged(s1, ORIGIN_ALTERNATIVE, self.reference)


class TestManyCandidates(WithdrawalTestCase):
    """Test 5: R has A, B and C; they are withdrawn one after the other, from the best one, and in another order."""

    @classmethod
    def scenario(cls):
        cls.sequence = cls.steps(T, [announce(64500, 64520, 64530), withdraw(64500), withdraw(64520), withdraw(64530)])
        cls.otherOrder = cls.steps(T, [announce(64500, 64520, 64530), withdraw(64530), withdraw(64500)])
        cls.references = {origins: cls.fresh(T, list(origins)) for origins in ((64520, 64530), (64530,), (64500, 64520), (64520,))}

    def test_the_next_route_becomes_the_best_one_at_each_step(self):
        expected = [({(100, A), (80, B), (60, C)}, A), ({(80, B), (60, C)}, B), ({(60, C)}, C)]
        for snapshot, (candidates, best) in zip(("S0", "S1", "S2"), expected):
            dump = self.sequence.dump(snapshot)
            self.assertEqual(self.entry(dump, R)[:2], (candidates, best), snapshot)
            self.assertEqual(self.entry(dump, 64503)[1], f"{R} {best}", snapshot)
            self.assertEqual(self.entry(dump, 64505)[1], f"64503 {R} {best}", snapshot)
        self.assertEqual(self.sequence.dump("S3"), "")

    def test_each_step_equals_a_simulation_without_the_withdrawn_routes(self):
        self.assertConverged(self.sequence.dump("S1"), T, self.references[(64520, 64530)])
        self.assertConverged(self.sequence.dump("S2"), T, self.references[(64530,)])

    def test_another_order(self):
        s1, s2 = self.otherOrder.dump("S1"), self.otherOrder.dump("S2")
        self.assertEqual(self.entry(s1, R)[:2], ({(100, A), (80, B)}, A))  # C was not the best route
        self.assertEqual(self.entry(s2, R)[:2], ({(80, B)}, B))
        self.assertConverged(s1, T, self.references[(64500, 64520)])
        self.assertConverged(s2, T, self.references[(64520,)])


class TestExportRules(WithdrawalTestCase):
    """Test 6: the new best route is sent only to the neighbors allowed by the export rules (valley-free), and a
    neighbor that had received the old route and may not receive the new one does not keep the old one."""

    @classmethod
    def scenario(cls):
        cls.main = cls.steps(T, [announce(64500, 64520), withdraw(64500)])
        cls.other = cls.steps(U_OTHER, [announce(64500, 64520), withdraw(64500)])
        cls.notExported = cls.steps(U_NOT_EXPORTED, [announce(64500, 64520), withdraw(64500)])
        cls.references = {
            "other": cls.fresh(U_OTHER, [64520]),
            "notExported": cls.fresh(U_NOT_EXPORTED, [64520]),
        }

    def test_a_peer_route_is_not_sent_to_providers_and_peers(self):
        """The provider 64504 and the peer 64501 had A from R; B, a peer route, may not reach them."""
        s0, s1 = self.main.dump("S0"), self.main.dump("S1")
        self.assertEqual(self.entry(s0, 64504)[1], f"{R} {A}")
        self.assertNotIn(f"64504 {P}", base.entriesOf(s1))
        self.assertIn((80, f"{R} {A}"), self.entry(s0, 64501)[0])
        self.assertEqual(self.entry(s1, 64501)[:2], ({(100, "64520")}, "64520"))
        self.assertConverged(s0, T)
        self.assertConverged(s1, T)

    def test_the_rules_of_the_neighbor_the_new_best_route_comes_from(self):
        s1 = self.other.dump("S1")
        self.assertEqual(self.entry(s1, 64502)[1], "64511 64521 64520")
        self.assertEqual(self.entry(s1, 64504)[:2], ({(100, "64502 64511 64521 64520")}, "64502 64511 64521 64520"))
        self.assertConverged(s1, U_OTHER, self.references["other"])

    def test_a_neighbor_that_may_not_receive_the_new_best_route_drops_the_old_one(self):
        s0, s1 = self.notExported.dump("S0"), self.notExported.dump("S1")
        self.assertEqual(self.entry(s0, 64504)[1], "64502 64510 64500")
        self.assertEqual(self.entry(s1, 64502)[1], "64501 64521 64520")
        self.assertNotIn(f"64504 {P}", base.entriesOf(s1))
        self.assertConverged(s1, U_NOT_EXPORTED, self.references["notExported"])


class TestROV(WithdrawalTestCase):
    """Test 7: ROV keeps working. 64505 hijacks P; R prefers its route (same length as A, lower peer ASN) and
    sends it to all its neighbors; R enables ROV and drops it. No AS may keep the invalid route through R.
    The neighbors of R do not receive A again: this is the known anomaly R2, not corrected here. Then the
    hijacker withdraws, and the network converges without obsolete routes."""

    ENABLE_ROV = f"Change non-BGP policy:\nAS {R} enable ROV\nend;\n"

    @classmethod
    def scenario(cls):
        cls.write("invalid.txt", f"64505 {P}\n")
        cls.run_ = cls.steps(T, [announce(64500, 64505), cls.ENABLE_ROV, withdraw(64505)], invalidSet=True)

    def test_rov_removes_the_invalid_route(self):
        s0, s1 = self.run_.dump("S0"), self.run_.dump("S1")
        self.assertEqual(self.entry(s0, R)[:2], ({(100, A), (100, "64503 64505")}, "64503 64505"))
        self.assertEqual(self.entry(s1, R)[:2], ({(100, A)}, A))

    def test_no_as_keeps_the_invalid_route_through_the_rov_as(self):
        s0, s1 = self.run_.dump("S0"), self.run_.dump("S1")
        self.assertEqual(self.entry(s0, 64504)[1], f"{R} 64503 64505")
        for (ASN, _), (candidates, best, flag) in state(s1).items():
            for path in {path for _, path in candidates} | {best}:
                self.assertNotIn(f"{R} 64503 64505", path or "", ASN)
        self.assertConverged(s1, T)

    def test_withdrawal_after_rov(self):
        s2 = self.run_.dump("S2")
        for candidates, best, _ in state(s2).values():
            for path in {path for _, path in candidates} | {best}:
                self.assertFalse((path or "").endswith("64505"), path)
        self.assertEqual(self.entry(s2, R)[:2], ({(100, A)}, A))
        self.assertConverged(s2, T)


class TestRandomBestRoute(WithdrawalTestCase):
    """Test 8: R has three equivalent routes; the origin of its best route withdraws twice. R chooses the next
    route in the order of randomBestRoute: the lowest peer ASN (false) or the random order of the seed (true)."""

    PEERS = [64541, 64542, 64543]  # the origin behind each peer is peer + 10
    SEEDS = [None, 1, 2, 3, 4]

    @classmethod
    def scenario(cls):
        cls.runs_, cls.references = {}, {}
        for seed in cls.SEEDS:
            order, peers = tieBreakSeed(seed), list(cls.PEERS)
            withdrawals = []
            for _ in range(2):
                best = winner(order, peers)
                withdrawals.append(best + 10)
                peers.remove(best)
            mode = dict(randomBestRoute="false" if seed is None else "true", runner=() if seed is None else ("--seed", str(seed)))
            cls.runs_[seed] = (withdrawals, cls.steps(EQUIVALENT, [announce(64551, 64552, 64553)] + [withdraw(o) for o in withdrawals], **mode))
            left = [o for o in (64551, 64552, 64553) if o not in withdrawals[:1]]
            cls.references[seed] = (cls.fresh(EQUIVALENT, left, **mode), cls.fresh(EQUIVALENT, [o for o in left if o != withdrawals[1]], **mode))

    def test_the_order_of_the_mode_chooses_the_new_best_route(self):
        for seed in self.SEEDS:
            withdrawals, run = self.runs_[seed]
            order = tieBreakSeed(seed)
            self.assertEqual(seedOf(run), order)
            peers = list(self.PEERS)
            for snapshot in ("S0", "S1", "S2"):
                best = winner(order, peers)
                dump = run.dump(snapshot)
                self.assertEqual(self.entry(dump, R)[1], f"{best} {best + 10}", f"seed {seed}, {snapshot}")
                self.assertEqual(self.entry(dump, 64503)[1], f"{R} {best} {best + 10}", f"seed {seed}, {snapshot}")
                peers.remove(best)

    def test_each_step_equals_a_simulation_without_the_withdrawn_routes(self):
        for seed in self.SEEDS:
            _, run = self.runs_[seed]
            self.assertConverged(run.dump("S1"), EQUIVALENT, self.references[seed][0])
            self.assertConverged(run.dump("S2"), EQUIVALENT, self.references[seed][1])

    def test_the_seeds_cover_different_orders(self):
        self.assertEqual(self.runs_[None][0], [64551, 64552])
        self.assertGreater(len({tuple(self.runs_[seed][0]) for seed in self.SEEDS}), 2)


class TestSnapshots(WithdrawalTestCase):
    """Test 9: the snapshots after a withdrawal hold the real state, and a restore gives the same result as
    the uninterrupted simulation. S0 before the withdrawals, S1 after the first, S2 after the second.
    Six more prefixes of 64530, which do not change (42 entries), keep S1 and S2 deltas."""

    OTHERS = "".join(f"AS 64530 announce 198.18.{i}.0/24;\n" for i in range(1, 7)) + "Simulate;\n"

    @classmethod
    def scenario(cls):
        cls.write("topology.txt", T)
        cls.db = cls.newDatabase()
        whole = cls.write("whole.txt", cls.OTHERS + announce(64500, 64520) + "Store;\n" + withdraw(64500) + "Store;\n"
                          + withdraw(64520) + "Store;\n")
        cls.whole = cls.simulate("--snapshot-db", cls.db, "--description", whole)
        cls.fromS1 = cls.simulate("--snapshot-db", cls.db, "--snapshot-id", "S1", "--description", cls.write("rest.txt", withdraw(64520) + "Store;\n"))
        cls.fromS0 = cls.simulate("--snapshot-db", cls.db, "--snapshot-id", "S0", "--description", cls.write("again.txt", withdraw(64500) + "Store;\n"))

    def test_the_delta_holds_every_entry_changed_by_the_withdrawal(self):
        for parent, snapshot in (("S0", "S1"), ("S1", "S2")):
            before, after = base.entriesOf(self.whole.dump(parent)), base.entriesOf(self.whole.dump(snapshot))
            changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
            documents = self.ribDocuments(self.db, snapshot)
            self.assertEqual(self.snapshots(self.db)[snapshot]["type"], "delta")
            self.assertEqual({f"{d['a']} {d['p']}" for d in documents}, changed, snapshot)
            self.assertEqual({f"{d['a']} {d['p']}" for d in documents if d.get("x")}, changed - after.keys(), snapshot)  # tombstones
            for document in documents:
                self.assertNotIn("u", document)
                self.assertNotIsInstance(document.get("b"), dict)  # the best route is always a candidate
            self.assertEqual(self.rebuild(self.db, snapshot), self.whole.dump(snapshot))

    def test_restore_after_the_withdrawal(self):
        self.assertEqual(self.fromS1.dump("restored"), self.whole.dump("S1"))
        self.assertEqual(self.fromS1.dump("final"), self.whole.dump("final"))
        self.assertNotIn(P, self.whole.dump("final"))
        self.assertEqual(len(base.entriesOf(self.whole.dump("final"))), 42)

    def test_withdrawal_after_a_restore(self):
        self.assertEqual(self.fromS0.dump("restored"), self.whole.dump("S0"))
        self.assertEqual(self.fromS0.dump("final"), self.whole.dump("S1"))
        branch = [s for s in self.snapshots(self.db).values() if s["parentId"] == "S0" and s["_id"] != "S1"]
        self.assertEqual(len(branch), 1)
        self.assertEqual(self.rebuild(self.db, branch[0]["_id"]), self.whole.dump("S1"))


class TestOffloading(WithdrawalTestCase):
    """The second phase runs also with the offloading (positive batchSize), here with the prefix in memory."""

    @classmethod
    def scenario(cls):
        cls.write("topology.txt", T)
        description = cls.write("offloading.txt", announce(64500, 64520) + withdraw(64500))
        offloadingDB = cls.newDatabase("internetsim_test_")
        cls.offloading = cls.simulate(description=description, batchSize=10, env=dict(os.environ, INTERNETSIM_MONGO_DB=offloadingDB))
        cls.reference = cls.fresh(T, [64520])

    def test_same_state_as_the_snapshot_mode(self):
        self.assertConverged(self.offloading.dump("final"), T, self.reference)


if __name__ == "__main__":
    unittest.main()
