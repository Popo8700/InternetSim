#include "MongoManager.h"

string MongoManager::uri = "mongodb://localhost:27017";
unique_ptr<mongocxx::instance> MongoManager::instance = nullptr;
unique_ptr<mongocxx::pool> MongoManager::pool = nullptr;
once_flag MongoManager::flag;

string MongoManager::databaseName()
{
    // Database of the offloading and of the traditional Store; ("RouteTable").
    // The tests set INTERNETSIM_MONGO_DB to a temporary database, so they never touch "RouteTable".
    const char *name = getenv("INTERNETSIM_MONGO_DB");
    return (name != nullptr && name[0] != '\0') ? string(name) : string("RouteTable");
}

void MongoManager::initialize()
{
    call_once(flag, [&]()
              {
        try {
            instance = make_unique<mongocxx::instance>();

            pool = make_unique<mongocxx::pool>(mongocxx::uri(uri));
            cout << "MongoDB initialized." << endl;

        } catch (const std::exception& e) {
            cerr << "MongoDB initialization failed: " << e.what() << endl;
            exit(EXIT_FAILURE);
        } });
}

mongocxx::pool &MongoManager::getPool()
{
    if (!pool)
    {
        cerr << "MongoManager::pool() called before init()" << endl;
        exit(EXIT_FAILURE);
    }
    return *pool;
}

mongocxx::pool::entry MongoManager::acquire()
{
    return getPool().acquire();
}
