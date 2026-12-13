#ifndef ROUTE_H
#define ROUTE_H

#include <string>
#include <vector>
#include <queue>
#include <memory>
#include <iostream>

using namespace std;

class Route
{
public:
    string prefix, ASPath, origin, community;
    unsigned short localPref;
    unsigned char pathLength, originPriority;

    // Last tie-break of the comparison operators: the peer AS with the lower tieBreakKey wins.
    // Set by setTieBreak before a simulation and never during it, so the threads only read them.
    static bool randomTieBreak;
    static unsigned long long tieBreakSeed;

    static void setTieBreak(bool random, unsigned long long seed);

    static unsigned long long tieBreakKey(int peerAS);

    Route();

    Route(const string &prefix, const unsigned short &localPref, const string &ASPath, const string &origin, const string &community = "");

    ~Route();

    static const string splitFirstAS(const string &ASPath);

    void preprocess();

    bool operator==(Route &route);

    bool operator!=(Route &route);

    bool operator>(shared_ptr<Route> route);

    bool operator>(Route &route);

    bool operator<(shared_ptr<Route> route);

    bool operator<(Route &route);
};

struct RouteCmp
{
    bool operator()(const shared_ptr<Route> lhs, const shared_ptr<Route> rhs) const;
};

#endif