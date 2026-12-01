#ifndef ROUTETABLE_H
#define ROUTETABLE_H

#include <cstring>
#include <cstdio>
#include <memory>
#include <unordered_map>
#include <unordered_set>
#include <mutex>
#include <utility>
#include <string>
#include <vector>

#include <bsoncxx/builder/basic/document.hpp>
#include <mongocxx/client.hpp>
#include <mongocxx/uri.hpp>
#include <mongocxx/exception/bulk_write_exception.hpp>
#include <bsoncxx/json.hpp>

#include "Route.h"
#include "Trie.h"
#include "MongoManager.h"

using namespace std;

class RouteTable
{
private:
    unordered_map<unsigned int, Trie> adjRIB;

    unordered_map<unsigned int, Route> bestRoute;

    unordered_set<unsigned int> needUpdateBest;

    int ASN;

    static mutex indexCreationMutex;

    static unordered_map<int, bool> indexCreationFlag;

    // Snapshot mode. An entry is the state of one prefix in this table: its candidate routes (adjRIB),
    // its best route and its needUpdateBest flag; it exists if at least one of the three is present.
    // "changed" records the entries modified since the last snapshot, each with a hash of its content
    // at that snapshot (0 if it did not exist), so that an entry modified and then restored is not
    // saved again. Like the tables, it is only modified while the AS lock is held.
    static bool trackChanges;

    unordered_map<unsigned int, size_t> changed;

    bool hasEntry(unsigned int prefixKey) const;

    size_t entryHash(unsigned int prefixKey);

    vector<unsigned int> entryKeys() const;

    void markChanged(unsigned int prefixKey);

    string entryDocument(const string &snapshotId, unsigned int prefixKey);

public:
    RouteTable(int ASN);

    ~RouteTable();

    shared_ptr<Route> insertRoute(shared_ptr<Route> rt);

    bool withdrawRoute(const string &AS, const string &prefix);

    shared_ptr<Route> updateBestRoute(shared_ptr<Route> route);

    shared_ptr<Route> getBestRoute(const string &prefix);

    void deleteRoute(shared_ptr<Route> route);

    void deleteRouteByPeerAS(const string &peerAS, const string &prefix = "");

    void showRoute(const string &prefix);

    void showRouteInDB(const string &prefix);

    unsigned long long countRoute();

    static char *strtokX(char *str, const char *delim, char **savePtr);

    static char *toBinaryIP(const char *prefix);

    static const int matchLen(const string &prefix, const string &subPre);

    void showBestRoute(const string &prefix);

    void store2DB();

    void fetchFromDB(const vector<string> &prefixes);

    int getOriginAS(const string &prefix);

    vector<shared_ptr<Route> > getRoutes(const string &prefix = "");

    // Snapshots (called only while no simulation is running)
    static void setTracking(bool enabled);

    vector<long long> countChanges();

    vector<string> exportEntries(const string &snapshotId, bool all);

    void clearChanges();

    long long countEntries() const;

    static int documentAS(const string &document);

    void loadEntry(const string &document);

    string dumpState();
};

#endif
