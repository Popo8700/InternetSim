import re
from enum import Enum, auto
from queue import Queue

from Topology import Topology
from Scheduler import Scheduler
from AS import AS
from Interpreter import Interpreter
from Extension import Extension


class CommandType(Enum):
    ANNOUNCE = auto()
    ANNOUNCE_TYPE_N = auto()
    WITHDRAW = auto()
    SIMULATE = auto()
    CHANGE_ROUTING_POLICY = auto()
    CHANGE_NON_BGP_POLICY = auto()
    SHOW_PEERS = auto()
    SHOW_ROUTES = auto()
    STORE = auto()


def offloadingEnabled(config):
    """The single switch between the two alternative modes, set by batchSize in config.ini:
    a positive batchSize enables the traditional offloading (Store; writes to RouteTable),
    -1 disables it and enables the snapshots (Store; creates a snapshot)."""

    batchSize = int(config["Setting"]["batchSize"])

    if batchSize == -1:
        return False

    if batchSize > 0:
        return True

    raise ValueError(f"Invalid batchSize {batchSize}: use a positive number (offloading) or -1 (snapshots)")


def randomBestRoute(config):
    """randomBestRoute in config.ini, the last tie-break of the best route, between routes equal in localPref,
    AS path length and origin: false (default, also when absent) for the peer with the lowest ASN, true for a
    random one among them, each with the same probability (Route::tieBreakKey)."""

    try:
        return config.getboolean("Setting", "randomBestRoute", fallback=False)
    except ValueError:
        raise ValueError(f"Invalid randomBestRoute {config['Setting']['randomBestRoute']}: use true or false") from None


def typeNTask(line, lineNum, topology):
    """The task of a Type-N announcement, "Prepend with [s1, ..., sN], AS H announce P;": H announces P to its
    neighbors with the fake AS path "H s1 ... sN", whose last AS sN is the apparent origin. "Prepend" is the
    syntax of the fork InternetSimCentrality, not the BGP prepending of one's own ASN. Only the AS numbers are
    checked: whether the suffix is a realistic Type-N path (real links, a single fake link H-s1) is up to the
    description."""

    result = re.match(r"Prepend with \[([^\]]*)\], AS (\d+) announce (.+);", line)

    if not result:
        raise SyntaxError(f"Invalid command at line {lineNum}: {line.strip()} (expected: Prepend with [s1, ..., sN], AS H announce P;)")

    ASN, prefix = int(result.group(2)), result.group(3)
    items = [item.strip() for item in result.group(1).split(",")]

    if items == [""]:
        raise ValueError(f"Line {lineNum}: the suffix of the Type-N announcement is empty")

    for item in items:
        if not re.fullmatch(r"[0-9]+", item):
            raise ValueError(f"Line {lineNum}: invalid AS number '{item}' in the suffix")

    suffix = [int(item) for item in items]

    if ASN not in topology.ASes:
        raise ValueError(f"Line {lineNum}: invalid AS number: {ASN} (the attacker is not in the topology)")

    for number in suffix:
        if number not in topology.ASes:
            raise ValueError(f"Line {lineNum}: invalid AS number: {number} (the suffix contains an AS that is not in the topology)")

    if ASN in suffix:
        raise ValueError(f"Line {lineNum}: the attacker AS {ASN} cannot be in its own suffix")

    return ("Announce", ASN, prefix, " ".join(map(str, suffix)))


class Engine:
    __slots__ = ("threadNum", "batchSize", "taskQueue", "scheduler", "command", "prefixInMem", "prefixInDB", "snapshots")

    def __init__(self, config, snapshots=None):

        self.threadNum = int(config["Setting"]["threadNum"])
        self.batchSize = int(config["Setting"]["batchSize"])  # -1 means do not enable offloading

        if offloadingEnabled(config) and snapshots is not None:
            raise ValueError("Snapshots and offloading are alternative: set batchSize = -1 to use snapshots")

        self.snapshots = snapshots  # Snapshot.SnapshotDB of the simulation, or None

        self.taskQueue = Queue()
        self.scheduler = Scheduler()

        self.prefixInMem = set()
        self.prefixInDB = set()

        self.command = [
            ("AS (\d+) announce (.+);", CommandType.ANNOUNCE),
            ("Prepend with ", CommandType.ANNOUNCE_TYPE_N),  # Type-N attack, parsed by typeNTask
            ("AS (\d+) withdraw (.+);", CommandType.WITHDRAW),
            ("Simulate;", CommandType.SIMULATE),
            ("Change routing policy:", CommandType.CHANGE_ROUTING_POLICY),
            ("Change non-BGP policy:", CommandType.CHANGE_NON_BGP_POLICY),
            ("AS (\d+) show peers;", CommandType.SHOW_PEERS),
            ("AS (\d+) show routes (.+);", CommandType.SHOW_ROUTES),
            ("Store;", CommandType.STORE)
        ]

    def parseDescriptionFile(self, descriptionFilePath, topology, startAfterLine=0):
        with open(descriptionFilePath, "r") as f:

            policyFlag = None  # Mark the type of the strategy block, None means no read-in
            policy = ""

            for lineNum, line in enumerate(f, 1):

                if lineNum <= startAfterLine:  # already executed before the restored snapshot
                    continue

                if line.startswith("#") or not line.strip():
                    continue

                line = re.sub(r" +", " ", line.strip(" "))

                flag = False  # Check whether the command is legal

                if policyFlag:
                    if line.startswith("end;"):
                        line = line.strip()
                        policy += line.strip(";")

                        interpreter = Interpreter()

                        if policyFlag == CommandType.CHANGE_ROUTING_POLICY:
                            peers = interpreter.changeRoutingPolicy(topology, policy)
                            for x, y in peers:
                                self.taskQueue.put(("Refresh", y, x))

                            self.simulate(topology, "refresh")

                            if self.snapshots is not None:
                                self.snapshots.recordPolicy("routing", policy)

                        elif policyFlag == CommandType.CHANGE_NON_BGP_POLICY:
                            ASes = interpreter.changeNonBGPPolicy(topology, policy)
                            
                            self.simulate(topology, "change", {"ROV ASes" : ASes})

                            if self.snapshots is not None:
                                self.snapshots.recordPolicy("nonbgp", policy)

                        policyFlag = None
                        policy = ""

                    else:
                        policy += line

                    continue

                for command in self.command:

                    result = re.match(command[0], line)

                    if result:

                        flag = True

                        if command[1] == CommandType.ANNOUNCE:

                            ASN = int(result.group(1))
                            prefix = result.group(2)

                            if ASN not in topology.ASes:
                                raise ValueError(f"Invalid AS number: {ASN}")

                            self.taskQueue.put(("Announce", ASN, prefix))

                        elif command[1] == CommandType.ANNOUNCE_TYPE_N:

                            self.taskQueue.put(typeNTask(line, lineNum, topology))

                        elif command[1] == CommandType.WITHDRAW:

                            ASN = int(result.group(1))
                            prefix = result.group(2)

                            if ASN not in topology.ASes:
                                raise ValueError(f"Invalid AS number: {ASN}")

                            self.taskQueue.put(("Withdraw", ASN, prefix))

                        elif command[1] == CommandType.SIMULATE:
                            self.simulate(topology)

                        elif command[1] == CommandType.CHANGE_ROUTING_POLICY:

                            policyFlag = CommandType.CHANGE_ROUTING_POLICY

                        elif command[1] == CommandType.CHANGE_NON_BGP_POLICY:

                            policyFlag = CommandType.CHANGE_NON_BGP_POLICY

                        elif command[1] == CommandType.SHOW_PEERS:

                            ASN = int(result.group(1))

                            if ASN not in topology.ASes:
                                raise ValueError(f"Invalid AS number: {ASN}")

                            peers = topology.ASes[ASN].getPeers()
                            ASNlist = []

                            for peer in peers:
                                ASNlist.append(peer[0])

                            print(f"AS {ASN}'s peers: {ASNlist}")

                        elif command[1] == CommandType.SHOW_ROUTES:

                            ASN = int(result.group(1))
                            prefix = result.group(2)

                            if ASN not in topology.ASes:
                                raise ValueError(f"Invalid AS number: {ASN}")

                            print(f"AS {ASN}'s route to {prefix}:")

                            if (self.batchSize==-1):
                                topology.ASes[ASN].showRoute(prefix)
                            
                            else:

                                if prefix not in self.prefixInDB:
                                    topology.ASes[ASN].showRoute(prefix)
                                
                                else:

                                    topology.ASes[ASN].showRouteInDB(prefix)
                            
                        elif command[1] == CommandType.STORE and self.batchSize == -1:

                            self.storeSnapshot(topology, descriptionFilePath, lineNum)

                        elif command[1] == CommandType.STORE:
                                
                            for AS in topology.ASes:
                                self.scheduler.push(("Store", AS))
    
                            self.prefixInDB.update(self.prefixInMem)
    
                            self.scheduler.process(self.threadNum)
    
                            self.prefixInMem.clear()

                if not flag:
                    raise SyntaxError(f"Invalid command: {line}")

    def simulate(self, topology, type=None, args=None):

        print("Simulation start")
        
        if (type == "change"):

            invalidSet = Extension.getInvalidSet()
            tmpQueue = Queue()
            ASes = args["ROV ASes"]

            if (self.batchSize != -1):
                
                needFetch = set()
                for attackerAS, prefix in invalidSet:
                    if (prefix in self.prefixInDB):
                        needFetch.add(prefix)
                    
                    else:
                        for AS in ASes:
                            if attackerAS == topology.ASes[AS].getOriginAS(prefix):
                                self.taskQueue.put(("Withdraw", AS, str(attackerAS), prefix))

                while not self.taskQueue.empty():
                    task = self.taskQueue.get()
                    tmpQueue.put(("UpdateBest", task[1], task[3]))
                    self.scheduler.push(task)
                
                self.scheduler.process(self.threadNum)

                while not tmpQueue.empty():
                    self.scheduler.push(tmpQueue.get())

                self.scheduler.process(self.threadNum)

                while (needFetch):

                    for AS in topology.ASes:
                        self.scheduler.push(("Store", AS))

                    self.prefixInDB.update(self.prefixInMem)

                    self.scheduler.process(self.threadNum)

                    k = 0
                    prefixes = []
                    while (k < self.batchSize):
                        prefixes.append(needFetch.pop())
                        k += 1
                        if (not needFetch):
                            break
                    
                    for AS in topology.ASes:
                        self.scheduler.push(("Fetch", AS, prefixes))

                    self.scheduler.process(self.threadNum)

                    self.prefixInMem = set(prefixes)
                    self.prefixInDB -= self.prefixInMem
                    
                    for attackerAS, prefix in invalidSet:
                        if (prefix in prefixes):
                            for AS in ASes:
                                if attackerAS == topology.ASes[AS].getOriginAS(prefix):
                                    self.taskQueue.put(("Withdraw", AS, str(attackerAS), prefix))
                            
                    while not self.taskQueue.empty():
                        task = self.taskQueue.get()
                        tmpQueue.put(("UpdateBest", task[1], task[3]))
                        self.scheduler.push(task)
                    
                    self.scheduler.process(self.threadNum)

                    while not tmpQueue.empty():
                        self.scheduler.push(tmpQueue.get())

                    self.scheduler.process(self.threadNum)
                
            else:
                                
                for attackerAS, prefix in invalidSet:
                    for AS in ASes:
                        if attackerAS == topology.ASes[AS].getOriginAS(prefix):
                            self.taskQueue.put(("Withdraw", AS, str(attackerAS), prefix))
                
                while not self.taskQueue.empty():
                    task = self.taskQueue.get()
                    tmpQueue.put(("UpdateBest", task[1], task[3]))
                    self.scheduler.push(task)

                self.scheduler.process(self.threadNum)

                while not tmpQueue.empty():
                    self.scheduler.push(tmpQueue.get())

                self.scheduler.process(self.threadNum)
                
        elif (type == "refresh"):

            if (self.batchSize != -1):
                needFetch = set(self.prefixInDB)
                
                for task in self.taskQueue.queue:
                    self.scheduler.push(task)
                
                self.scheduler.process(self.threadNum)

                while (needFetch):

                    for AS in topology.ASes:
                        self.scheduler.push(("Store", AS))

                    self.prefixInDB.update(self.prefixInMem)

                    self.scheduler.process(self.threadNum)

                    k = 0
                    prefixes = []
                    while (k < self.batchSize):
                        prefixes.append(needFetch.pop())
                        k += 1
                        if (not needFetch):
                            break
                    
                    for AS in topology.ASes:
                        self.scheduler.push(("Fetch", AS, prefixes))

                    self.scheduler.process(self.threadNum)

                    self.prefixInMem = set(prefixes)
                    self.prefixInDB -= self.prefixInMem
                    
                    for task in self.taskQueue.queue:
                        self.scheduler.push(task)
                    
                    self.scheduler.process(self.threadNum)

            else:
                while not self.taskQueue.empty():
                    self.scheduler.push(self.taskQueue.get())

                self.scheduler.process(self.threadNum)
        else:

            if (self.batchSize != -1):
                needFetch = set()
                tmpQueue = Queue()
                
                while not self.taskQueue.empty():
                    
                    task = self.taskQueue.get()
                    tmpQueue.put(task)
                    prefix = task[2]
                    
                    if (prefix not in self.prefixInDB):
                        if prefix not in self.prefixInMem:
                            self.prefixInMem.add(prefix)
                    else:
                        self.prefixInDB.remove(prefix)
                        needFetch.add(prefix)

                    if (len(self.prefixInMem) + len(needFetch)==self.batchSize) or self.taskQueue.empty():

                        if (len(needFetch) > 0):
                            for AS in topology.ASes:
                                self.scheduler.push(("Fetch", AS, needFetch))

                            self.prefixInMem.update(needFetch)
                            needFetch.clear()
                            self.scheduler.process(self.threadNum)
                        
                        withdrawals = []

                        while not tmpQueue.empty():
                            task = tmpQueue.get()
                            self.scheduler.push(task)

                            if task[0] == "Withdraw":
                                withdrawals.append(task)

                        self.scheduler.process(self.threadNum)

                        self.updateBestRoutes(withdrawals)

                        if len(self.prefixInMem)==self.batchSize:
                            for AS in topology.ASes:
                                self.scheduler.push(("Store", AS))

                            self.prefixInDB.update(self.prefixInMem)
                            self.prefixInMem.clear()

                            self.scheduler.process(self.threadNum)
            
            else:

                withdrawals = []

                while not self.taskQueue.empty():
                    
                    task = self.taskQueue.get()
                    self.scheduler.push(task)

                    if task[0] == "Withdraw":
                        withdrawals.append(task)

                self.scheduler.process(self.threadNum)

                self.updateBestRoutes(withdrawals)

        print("Simulation complete")

    def updateBestRoutes(self, withdrawals):
        """Second phase of the withdrawals, as for ROV (type "change" above). The first phase, now complete for
        all the tasks, has removed with W messages the routes that depended on the withdrawn ones and has marked
        the entries to recalculate (needUpdateBest). Now each AS that withdrew a prefix starts the recalculation:
        the marked ASes choose their best route again among the remaining candidates and announce it to their
        neighbors (U messages), or notify them (T messages) so that they do the same."""

        for task in withdrawals:
            self.scheduler.push(("UpdateBest", task[1], task[2]))

        if withdrawals:
            self.scheduler.process(self.threadNum)

    def storeSnapshot(self, topology, descriptionFilePath, lineNum):
        """Store; in snapshot mode: a new snapshot of the converged state; the tables stay in memory."""

        if self.snapshots is None:
            raise RuntimeError(f"Store; at line {lineNum}: snapshot mode (batchSize = -1) needs a simulation database (--snapshot-db)")

        if not self.taskQueue.empty():
            raise RuntimeError(f"Store; at line {lineNum}: some commands are not simulated yet (add Simulate; before Store;)")

        self.snapshots.store(topology, descriptionFilePath, lineNum)

    def run(self, descriptionFilePath, topology, startAfterLine=0):
        self.parseDescriptionFile(descriptionFilePath, topology, startAfterLine)
