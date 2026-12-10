// JoltConsumer
//
// Modes:
//   1. Stream mode, compatible with the cde2.streams.binary producer.
//   2. Rail mode, reads CDE2TRK1/CDE2TRK2 trajectory rails and drives Jolt at
//      a fixed physics timestep.
//   3. Encounter queries, sweeps SI spheres along the live game's relative trajectories.

#include <Jolt/Jolt.h>
#include <Jolt/RegisterTypes.h>
#include <Jolt/Core/Factory.h>
#include <Jolt/Core/JobSystemThreadPool.h>
#include <Jolt/Core/TempAllocator.h>
#include <Jolt/Physics/Body/BodyActivationListener.h>
#include <Jolt/Physics/Body/Body.h>
#include <Jolt/Physics/Body/BodyCreationSettings.h>
#include <Jolt/Physics/Collision/ContactListener.h>
#include <Jolt/Physics/Collision/CollideShape.h>
#include <Jolt/Physics/Collision/CollisionDispatch.h>
#include <Jolt/Physics/Collision/CollisionCollectorImpl.h>
#include <Jolt/Physics/Collision/ShapeCast.h>
#include <Jolt/Physics/Collision/Shape/SphereShape.h>
#include <Jolt/Physics/PhysicsSettings.h>
#include <Jolt/Physics/PhysicsSystem.h>

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>
#include <fcntl.h>
#include <io.h>
#pragma comment(lib, "ws2_32.lib")
using socklen_t = int;
#define SHUT_RDWR SD_BOTH
#else
#include <arpa/inet.h>
#include <netdb.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>
#define SOCKET int
#define INVALID_SOCKET (-1)
#define SOCKET_ERROR (-1)
#define closesocket close
#endif

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cctype>
#include <cmath>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <filesystem>
#include <iomanip>
#include <iostream>
#include <limits>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>
#include "encounter_sweep.h"
#include "rail_contact_sweep.h"
#include "rail_metadata.h"

JPH_SUPPRESS_WARNINGS

using namespace JPH;
using namespace std;

constexpr uint32_t MAGIC_CREATE_BODIES = 0x4A4F4C42;
constexpr uint32_t MAGIC_CATALOG       = 0x4A4F4C54;
constexpr uint32_t MAGIC_SNAPSHOT      = 0x4A4F4C53;
constexpr uint32_t MAGIC_SNAPSHOT_F64  = 0x4A4F4C44;
constexpr uint32_t MAGIC_DISCONTINUITY = 0x4A4F4C52;
constexpr uint32_t MAGIC_END           = 0x4A4F4C45;
constexpr char     RAIL_MAGIC[]        = "CDE2TRK1";

#pragma pack(push, 1)
struct ParticleState
{
    uint32_t body_index;
    float    x, y, z;
    float    vx, vy, vz;
};
static_assert(sizeof(ParticleState) == 28, "ParticleState must be 28 bytes");

struct ParticleStateF64
{
    uint32_t body_index;
    double x, y, z;
    double vx, vy, vz;
};
static_assert(sizeof(ParticleStateF64) == 52);
static_assert(sizeof(Real) == sizeof(double), "Orbital positions require a double-precision Jolt build");

#pragma pack(pop)
using cde2_rail::RailState;

namespace Layers
{
    static constexpr ObjectLayer NON_MOVING = 0;
    static constexpr ObjectLayer MOVING     = 1;
    static constexpr ObjectLayer NUM_LAYERS = 2;
}

namespace BroadPhaseLayers
{
    static constexpr BroadPhaseLayer NON_MOVING(0);
    static constexpr BroadPhaseLayer MOVING(1);
    static constexpr uint            NUM_LAYERS(2);
}

class ObjectLayerPairFilterImpl : public ObjectLayerPairFilter
{
public:
    bool ShouldCollide(ObjectLayer inObj1, ObjectLayer inObj2) const override
    {
        switch (inObj1)
        {
        case Layers::NON_MOVING: return inObj2 == Layers::MOVING;
        case Layers::MOVING:     return true;
        default:                 return false;
        }
    }
};

class BPLayerInterfaceImpl final : public BroadPhaseLayerInterface
{
public:
    BPLayerInterfaceImpl()
    {
        mMapping[Layers::NON_MOVING] = BroadPhaseLayers::NON_MOVING;
        mMapping[Layers::MOVING]     = BroadPhaseLayers::MOVING;
    }

    uint GetNumBroadPhaseLayers() const override
    {
        return BroadPhaseLayers::NUM_LAYERS;
    }

    BroadPhaseLayer GetBroadPhaseLayer(ObjectLayer inLayer) const override
    {
        return mMapping[inLayer];
    }

    const char *GetBroadPhaseLayerName(BroadPhaseLayer inLayer) const override
    {
        switch ((BroadPhaseLayer::Type)inLayer)
        {
        case (BroadPhaseLayer::Type)BroadPhaseLayers::NON_MOVING: return "NON_MOVING";
        case (BroadPhaseLayer::Type)BroadPhaseLayers::MOVING:     return "MOVING";
        default:                                                  return "INVALID";
        }
    }

private:
    BroadPhaseLayer mMapping[Layers::NUM_LAYERS];
};

class ObjectVsBroadPhaseLayerFilterImpl : public ObjectVsBroadPhaseLayerFilter
{
public:
    bool ShouldCollide(ObjectLayer inLayer, BroadPhaseLayer inBP) const override
    {
        switch (inLayer)
        {
        case Layers::NON_MOVING: return inBP == BroadPhaseLayers::MOVING;
        case Layers::MOVING:     return true;
        default:                 return false;
        }
    }
};

using SourceIndexPair = pair<uint64_t, uint64_t>;

class CollisionEventListener final : public ContactListener
{
public:
    void OnContactAdded(
        const Body &inBody1,
        const Body &inBody2,
        const ContactManifold &manifold,
        ContactSettings &) override
    {
        const uint64_t a = inBody1.GetUserData(), b = inBody2.GetUserData();
        const double depth = manifold.mPenetrationDepth;
        // Update joins the Jolt workers before the main thread drains the events.
        lock_guard<mutex> lock(mMutex);
        mPendingBegins.try_emplace(minmax(a, b), depth);
    }

    map<SourceIndexPair, double> DrainBegins()
    {
        map<SourceIndexPair, double> events;
        lock_guard<mutex> lock(mMutex);
        events.swap(mPendingBegins);
        return events;
    }

private:
    mutex mMutex;
    map<SourceIndexPair, double> mPendingBegins;
};

struct StreamBody
{
    string name;
    float radius;
    BodyID id;
    DVec3 previous = DVec3::sZero();
    DVec3 position = DVec3::sZero();
    bool sampled = false;
};

static void EmitCollisionBegin(SourceIndexPair pair, double simulation_time_s, uint64_t step,
                               const vector<StreamBody> *catalog = nullptr,
                               optional<double> contact_time_s = nullopt,
                               optional<double> penetration_depth = nullopt)
{
    ostringstream event;
    event << setprecision(17) << "{\"schema\":\"cde2.jolt.collision_begin.v1\",\"type\":\"collision_begin\"";
    auto body = [&](const char *key, uint64_t index) {
        event << ",\"" << key << "\":{\"user_data\":" << index << ",\"source_index\":" << index;
        if (catalog) event << ",\"body_id\":" << quoted(catalog->at(index).name);
        event << '}';
    };
    body("body_a", pair.first);
    body("body_b", pair.second);
    event << ",\"simulation_time_s\":";
    if (std::isfinite(simulation_time_s))
        event << simulation_time_s;
    else
        event << "null";
    if (contact_time_s && isfinite(*contact_time_s))
        event << ",\"contact_time_s\":" << *contact_time_s;
    if (penetration_depth)
        event << ",\"penetration_depth\":" << *penetration_depth;
    event << ",\"step\":" << step << '}';
    cout << event.str() << endl;
}

template<bool ToStderr>
static void TraceImpl(const char *inFMT, ...)
{
    va_list list;
    va_start(list, inFMT);
    char buf[1024];
    vsnprintf(buf, sizeof(buf), inFMT, list);
    va_end(list);
    (ToStderr ? cerr : cout) << buf << endl;
}

#ifdef JPH_ENABLE_ASSERTS
template<bool ToStderr>
static bool AssertFailedImpl(const char *inExpr, const char *inMsg, const char *inFile, uint inLine)
{
    (ToStderr ? cerr : cout) << inFile << ":" << inLine << ": (" << inExpr << ") " << (inMsg ? inMsg : "") << endl;
    return true;
}
#endif

struct Options
{
    uint16_t port = 7777;
    uint16_t control_port = 0;
    string rails_path;
    string timing_log;
    double physics_dt = 1.0 / 60.0;
    double time_scale = 1.0;
    double duration_seconds = -1.0;
    double position_scale = 1.0e-11;
    optional<double> radius_scale;
    string origin_body;
    uint threads = 0;
    uint collision_steps = 1;
    bool realtime = true;
};

struct BodyDesc
{
    string id;
    string display_name;
    double radius = 1.0;
    double mass = 1.0;
    int planet_target = 0;
    bool spacecraft = false;
    bool hermite = true;
};

static string ToLower(string value)
{
    transform(value.begin(), value.end(), value.begin(), [](unsigned char c) { return (char)tolower(c); });
    return value;
}

// Numeric IDs and standard SPICE target names both occur in Rail metadata.
// A planetary system barycenter has ID n and its planet has ID n * 100 + 99.
static int RailPlanetTarget(string name, double code)
{
    static const string planets[] = {"mercury", "venus", "earth", "mars", "jupiter",
                                     "saturn", "uranus", "neptune", "pluto"};
    name = ToLower(std::move(name));
    for (int system = 1; system <= 9; ++system)
    {
        const string &planet = planets[system - 1];
        const int center = system * 100 + 99;
        if (code == system || name == to_string(system) || name == planet + " barycenter") return system;
        if (code == center || name == to_string(center) || name == planet) return center;
    }
    return 0;
}

static bool IsFlightObject(string group)
{
    group = ToLower(std::move(group));
    return group == "ship" || group == "spacecraft" || group == "probe";
}

static BodyDesc RailBody(const cde2_rail::Json &obj, bool hermite)
{
    BodyDesc body;
    body.id = obj.at("body_id").string();
    body.display_name = obj.object.count("display_name") ? obj.at("display_name").string() : body.id;
    body.radius = obj.object.count("radius") ? obj.at("radius").numeric() : 0;
    if (obj.object.count("mass_kg")) body.mass = obj.at("mass_kg").numeric();
    if (auto target = obj.object.find("spice_target"); target != obj.object.end())
        body.planet_target = RailPlanetTarget(target->second.text, target->second.number);
    const auto tags = obj.object.find("tags");
    if (obj.object.count("group")) body.spacecraft = IsFlightObject(obj.at("group").string());
    else if (tags != obj.object.end() && tags->second.object.count("group"))
        body.spacecraft = IsFlightObject(tags->second.at("group").string());
    body.hermite = hermite;
    return body;
}

static bool ReadAll(SOCKET sock, char *buf, size_t n)
{
    size_t received = 0;
    while (received < n)
    {
        int r = recv(sock, buf + received, (int)(n - received), 0);
        if (r <= 0)
            return false;
        received += (size_t)r;
    }
    return true;
}

static size_t FindValueStart(const string &json, const string &key)
{
    string needle = "\"" + key + "\"";
    size_t pos = json.find(needle);
    if (pos == string::npos)
        return string::npos;
    pos = json.find(':', pos + needle.size());
    if (pos == string::npos)
        return string::npos;
    ++pos;
    while (pos < json.size() && isspace((unsigned char)json[pos]))
        ++pos;
    return pos;
}

static string JsonString(const string &json, const string &key, const string &fallback = "")
{
    size_t pos = FindValueStart(json, key);
    if (pos == string::npos || pos >= json.size() || json[pos] != '"')
        return fallback;
    ++pos;
    string out;
    while (pos < json.size())
    {
        char c = json[pos++];
        if (c == '\\' && pos < json.size())
        {
            out.push_back(json[pos++]);
            continue;
        }
        if (c == '"')
            break;
        out.push_back(c);
    }
    return out;
}

static double JsonNumber(const string &json, const string &key, double fallback = 0.0)
{
    size_t pos = FindValueStart(json, key);
    if (pos == string::npos)
        return fallback;
    char *end = nullptr;
    double value = strtod(json.c_str() + pos, &end);
    return end == json.c_str() + pos ? fallback : value;
}

static bool JsonHasKey(const string &json, const string &key)
{
    return FindValueStart(json, key) != string::npos;
}

static bool JsonBool(const string &json, const string &key, bool fallback = false)
{
    size_t pos = FindValueStart(json, key);
    if (pos == string::npos)
        return fallback;
    string lower;
    while (pos < json.size() && isalpha((unsigned char)json[pos]))
        lower.push_back((char)tolower((unsigned char)json[pos++]));
    if (lower == "true")
        return true;
    if (lower == "false")
        return false;
    return JsonNumber(json, key, fallback ? 1.0 : 0.0) != 0.0;
}

struct RuntimeTiming
{
    explicit RuntimeTiming(double initial_scale, double physics_dt)
        : time_scale(initial_scale), output_fps(physics_dt > 0.0 ? 1.0 / physics_dt : 60.0), paused(false), version(0)
    {
    }

    atomic<double> time_scale;
    double output_fps;
    atomic<bool> paused;
    atomic<uint64_t> version;
};

static string RuntimeTimingPacket(const RuntimeTiming &timing, bool ok = true, const string &error = "")
{
    double scale = timing.time_scale.load();
    double fps = timing.output_fps;
    double dt_out = fps > 0.0 ? scale / fps : 0.0;
    string packet = string("{\"type\":\"runtime_timing\",\"output_role\":\"physical\",\"ok\":") + (ok ? "true" : "false") +
                    ",\"time_scale\":" + to_string(scale) +
                    ",\"output_fps\":" + to_string(fps) +
                    ",\"dt_out\":" + to_string(dt_out) +
                    ",\"paused\":" + (timing.paused.load() ? "true" : "false");
    if (!error.empty())
        packet += ",\"error\":\"" + error + "\"";
    packet += "}\n";
    return packet;
}

static bool ReadLine(SOCKET sock, string &line)
{
    line.clear();
    char ch = 0;
    while (true)
    {
        int r = recv(sock, &ch, 1, 0);
        if (r <= 0)
            return !line.empty();
        if (ch == '\n')
            return true;
        if (ch != '\r')
            line.push_back(ch);
    }
}

static void SendString(SOCKET sock, const string &value)
{
    const char *data = value.c_str();
    size_t remaining = value.size();
    while (remaining > 0)
    {
        int sent = send(sock, data, (int)remaining, 0);
        if (sent <= 0)
            return;
        data += sent;
        remaining -= (size_t)sent;
    }
}

static void ApplyRuntimeTimingCommand(RuntimeTiming &timing, const string &json, SOCKET client)
{
    if (JsonString(json, "command") != "runtime_timing")
    {
        SendString(client, RuntimeTimingPacket(timing, false, "not a runtime_timing command"));
        return;
    }

    bool changed = false;
    bool next_paused = timing.paused.load();
    bool pause_set = JsonHasKey(json, "paused");
    if (JsonHasKey(json, "time_scale"))
    {
        double requested = JsonNumber(json, "time_scale", timing.time_scale.load());
        if (!isfinite(requested))
        {
            SendString(client, RuntimeTimingPacket(timing, false, "time_scale must be finite"));
            return;
        }
        if (requested <= 0.0)
        {
            next_paused = true;
        }
        else
        {
            timing.time_scale.store(requested);
            changed = true;
            if (!pause_set)
                next_paused = false;
        }
    }
    if (pause_set)
        next_paused = JsonBool(json, "paused", next_paused);
    if (next_paused != timing.paused.load())
    {
        timing.paused.store(next_paused);
        changed = true;
    }
    if (changed)
        timing.version.fetch_add(1);
    SendString(client, RuntimeTimingPacket(timing, true));
}

static SOCKET OpenControlServer(uint16_t port)
{
#ifdef _WIN32
    WSADATA wsa;
    WSAStartup(MAKEWORD(2, 2), &wsa);
#endif
    SOCKET server_sock = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (server_sock == INVALID_SOCKET)
        throw runtime_error("Failed to create control socket");
    int opt = 1;
    setsockopt(server_sock, SOL_SOCKET, SO_REUSEADDR, (const char *)&opt, sizeof(opt));
    sockaddr_in addr = {};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = htons(port);
    if (::bind(server_sock, (sockaddr *)&addr, sizeof(addr)) == SOCKET_ERROR)
    {
        closesocket(server_sock);
        throw runtime_error("Control bind failed");
    }
    if (listen(server_sock, 4) == SOCKET_ERROR)
    {
        closesocket(server_sock);
        throw runtime_error("Control listen failed");
    }
    return server_sock;
}

static void StartControlThread(uint16_t port, RuntimeTiming &timing)
{
    if (port == 0)
        return;
    thread([port, &timing]() {
        try
        {
            SOCKET server_sock = OpenControlServer(port);
            cout << "[JoltConsumer] runtime control listening on 127.0.0.1:" << port << endl;
            while (true)
            {
                sockaddr_in client_addr = {};
                socklen_t client_len = sizeof(client_addr);
                SOCKET client = accept(server_sock, (sockaddr *)&client_addr, &client_len);
                if (client == INVALID_SOCKET)
                    break;
                string line;
                while (ReadLine(client, line))
                    ApplyRuntimeTimingCommand(timing, line, client);
                closesocket(client);
            }
            closesocket(server_sock);
        }
        catch (const exception &exc)
        {
            cerr << "[JoltConsumer] control server error: " << exc.what() << endl;
        }
    }).detach();
}

static vector<string> JsonBodyObjects(const string &json)
{
    vector<string> objects;
    size_t key = json.find("\"bodies\"");
    if (key == string::npos)
        return objects;
    size_t array = json.find('[', key);
    if (array == string::npos)
        return objects;

    bool in_string = false;
    bool escape = false;
    int depth = 0;
    size_t object_start = string::npos;
    for (size_t i = array + 1; i < json.size(); ++i)
    {
        char c = json[i];
        if (escape)
        {
            escape = false;
            continue;
        }
        if (c == '\\')
        {
            escape = true;
            continue;
        }
        if (c == '"')
        {
            in_string = !in_string;
            continue;
        }
        if (in_string)
            continue;
        if (c == '{')
        {
            if (depth == 0)
                object_start = i;
            ++depth;
        }
        else if (c == '}')
        {
            --depth;
            if (depth == 0 && object_start != string::npos)
            {
                objects.push_back(json.substr(object_start, i - object_start + 1));
                object_start = string::npos;
            }
        }
        else if (c == ']' && depth == 0)
        {
            break;
        }
    }
    return objects;
}

class RailEphemerisProvider
{
public:
    struct KnotSpan
    {
        double start, end;
        const vector<RailState> &left, &right;
    };

    explicit RailEphemerisProvider(const string &path)
    {
        mFile.open(path, ios::binary);
        if (!mFile)
            throw runtime_error("Could not open rail cache: " + path);

        char magic[8] = {};
        mFile.read(magic, 8);
        mHermite = memcmp(magic, "CDE2TRK2", 8) == 0;
        if (!mHermite && memcmp(magic, RAIL_MAGIC, 8) != 0)
            throw runtime_error("Unsupported rail cache magic: " + path);

        uint32_t header_len = 0;
        mFile.read(reinterpret_cast<char *>(&header_len), sizeof(header_len));
        if (!mFile || header_len == 0 || header_len > 4*1024*1024)
            throw runtime_error("Invalid rail header length: " + path);

        mHeader.resize(header_len);
        mFile.read(mHeader.data(), header_len);
        if (!mFile) throw runtime_error("Truncated Rail header");
        mDataOffset = 8 + sizeof(uint32_t) + header_len;

        const double frames=JsonNumber(mHeader,"frame_count"), bodies=JsonNumber(mHeader,"body_count");
        for(double value:{frames,bodies}) if(!isfinite(value) || value<1 || value>numeric_limits<uint32_t>::max() || floor(value)!=value)
            throw runtime_error("Invalid Rail dimensions");
        mFrameCount = (uint32_t)frames;
        mBodyCount = (uint32_t)bodies;
        mSampleDt = JsonNumber(mHeader, "sample_dt_seconds", 0.0);
        mDuration = JsonNumber(mHeader, "duration_seconds", (mFrameCount > 0 ? (mFrameCount - 1) * mSampleDt : 0.0));
        const string policy = JsonString(mHeader,"interpolation");
        if (mHermite) {
            cde2_rail::Metadata meta(mHeader);
            mFrameCount=uint32_t(meta.frames);mBodyCount=uint32_t(meta.bodies);
            mSampleDt=meta.dt;mStart=meta.start;mEnd=meta.end;mDuration=mEnd-mStart;
            for (const auto &obj : meta.json.at("bodies").array)
                mBodies.push_back(RailBody(obj, true));
        } else if (!policy.empty() && policy!="linear-v1" && policy!="linear_or_hermite_runtime") {
            throw runtime_error("Unsupported legacy Rail policy");
        }
        if (mFrameCount == 0 || mBodyCount == 0 || !isfinite(mSampleDt) || mSampleDt <= 0.0)
            throw runtime_error("Invalid rail header values");

        if(!mHermite) for (const string &obj : JsonBodyObjects(mHeader))
        {
            BodyDesc body;
            body.id = JsonString(obj, "body_id", "rail_body");
            body.display_name = JsonString(obj, "display_name", body.id);
            body.radius = JsonNumber(obj, "radius", 0.0);
            body.mass = JsonNumber(obj, "mass_kg", 1.0);
            body.planet_target = RailPlanetTarget(JsonString(obj, "spice_target"), JsonNumber(obj, "spice_target"));
            body.spacecraft = IsFlightObject(JsonString(obj, "group"));
            body.hermite = false;
            mBodies.push_back(body);
        }
        if (mBodies.size() != mBodyCount)
            throw runtime_error("Rail body metadata count does not match body_count");

        mFile.seekg(0, ios::end);
        const uint64_t actual = (uint64_t)mFile.tellg() - mDataOffset;
        const uint64_t rows = (uint64_t)mFrameCount * (uint64_t)mBodyCount;
        if (rows > numeric_limits<uint64_t>::max() / sizeof(RailState))
            throw runtime_error("Rail dimensions overflow file size");
        const uint64_t expected = rows * sizeof(RailState);
        if (actual != expected)
            throw runtime_error("Rail data size mismatch");
        if (mHermite) {
            // Validate every state through the same open file, with bounded
            // sequential I/O. Per-frame seeks are very expensive on WSL 9p
            // when a year of 120-second knots contains 262801 frames.
            constexpr size_t validation_rows = (1024 * 1024) / sizeof(RailState);
            vector<RailState> buffer((size_t)min<uint64_t>(rows, validation_rows));
            mFile.seekg((streamoff)mDataOffset, ios::beg);
            for (uint64_t remaining = rows; remaining > 0;) {
                const size_t count = (size_t)min<uint64_t>(remaining, buffer.size());
                mFile.read(reinterpret_cast<char *>(buffer.data()), (streamsize)(count * sizeof(RailState)));
                if (!mFile) throw runtime_error("Truncated Rail state data");
                for (size_t i = 0; i < count; ++i) {
                    const double* values = reinterpret_cast<const double*>(&buffer[i]);
                    for (size_t j = 0; j < 6; ++j)
                        if (!isfinite(values[j])) throw runtime_error("Non-finite Rail state");
                }
                remaining -= count;
            }
        }
    }

    const vector<BodyDesc> &Bodies() const { return mBodies; }
    double Duration() const { return mDuration; }
    optional<KnotSpan> SpanAt(double time)
    {
        const double last = mHermite ? mEnd : (mFrameCount - 1)*mSampleDt;
        if (mFrameCount < 2 || time >= last) return nullopt; // A legacy Rail holds its last pose.
        cde2_rail::Interval q;
        // Use the same right-hand knot ownership as the Hermite sampler,
        // including a shortened final interval. V1 always has uniform knots.
        if (!cde2_rail::interval(time, mFrameCount, mSampleDt, true, mStart, last, q))
            throw runtime_error("Rail sweep outside coverage");
        const uint32_t left = uint32_t(q.left);
        const double end = left + 1 == mFrameCount - 1 ? last : mStart + (left + 1)*mSampleDt;
        return KnotSpan{mStart + left*mSampleDt, end, ReadFrame(left), ReadFrame(left+1)};
    }
    void RequireCoverage(double start,double end) const {
        if(mHermite && (!isfinite(start) || !isfinite(end) || start>end || start<mStart || end>mEnd))
            throw runtime_error("Requested runtime exceeds Rail coverage");
    }

    vector<RailState> Sample(double time_seconds)
    {
        if (mHermite) {
            cde2_rail::Interval q;
            if(!cde2_rail::interval(time_seconds,mFrameCount,mSampleDt,true,mStart,mEnd,q))
                throw runtime_error("Rail query outside coverage");
            const auto &a = ReadFrame(uint32_t(q.left));
            const auto &b = ReadFrame(uint32_t(q.left + 1));
            vector<RailState> out(mBodyCount);
            for(uint32_t i=0;i<mBodyCount;++i)
                if(!cde2_rail::evaluate(reinterpret_cast<const double*>(&a[i]),reinterpret_cast<const double*>(&b[i]),
                    q,true,reinterpret_cast<double*>(&out[i]))) throw runtime_error("Non-finite Rail state");
            return out;
        }
        if (time_seconds < 0.0)
            time_seconds = 0.0;
        if (time_seconds > mDuration)
            time_seconds = mDuration;

        double position = time_seconds / mSampleDt;
        uint32_t left = (uint32_t)floor(position);
        if (left >= mFrameCount - 1)
            return ReadFrame(mFrameCount - 1);

        double alpha = position - (double)left;
        const auto &a = ReadFrame(left);
        const auto &b = ReadFrame(left + 1);
        vector<RailState> out(mBodyCount);
        for (uint32_t i = 0; i < mBodyCount; ++i)
        {
            out[i].x  = a[i].x  + (b[i].x  - a[i].x)  * alpha;
            out[i].y  = a[i].y  + (b[i].y  - a[i].y)  * alpha;
            out[i].z  = a[i].z  + (b[i].z  - a[i].z)  * alpha;
            out[i].vx = a[i].vx + (b[i].vx - a[i].vx) * alpha;
            out[i].vy = a[i].vy + (b[i].vy - a[i].vy) * alpha;
            out[i].vz = a[i].vz + (b[i].vz - a[i].vz) * alpha;
        }
        return out;
    }

private:
    struct CachedFrame
    {
        uint32_t index = numeric_limits<uint32_t>::max();
        vector<RailState> states;
    };
    CachedFrame mFrames[2];

    const vector<RailState> &ReadFrame(uint32_t frame_index)
    {
        // Consecutive knots occupy different slots. Both references stay valid
        // through interpolation, including reverse and out-of-order queries.
        auto &frame = mFrames[frame_index % 2];
        if (frame.index == frame_index) return frame.states;
        frame.states.resize(mBodyCount);
        const uint64_t offset = mDataOffset + uint64_t(frame_index) * mBodyCount * sizeof(RailState);
        mFile.seekg(streamoff(offset), ios::beg);
        mFile.read(reinterpret_cast<char *>(frame.states.data()), streamsize(frame.states.size() * sizeof(RailState)));
        if (!mFile)
            throw runtime_error("Failed to read rail frame");
        frame.index = frame_index;
        return frame.states;
    }

    ifstream mFile;
    string mHeader;
    uint64_t mDataOffset = 0;
    uint32_t mFrameCount = 0;
    uint32_t mBodyCount = 0;
    double mSampleDt = 0.0;
    double mDuration = 0.0;
    bool mHermite = false;
    double mStart = 0, mEnd = 0;
    vector<BodyDesc> mBodies;
};

class JoltFoundation
{
public:
    explicit JoltFoundation(bool binary_stdout = false)
    {
        RegisterDefaultAllocator();
        Trace = binary_stdout ? TraceImpl<true> : TraceImpl<false>;
        JPH_IF_ENABLE_ASSERTS(AssertFailed = binary_stdout ? AssertFailedImpl<true> : AssertFailedImpl<false>;)
        Factory::sInstance = new Factory();
        RegisterTypes();
    }

    ~JoltFoundation()
    {
        UnregisterTypes();
        delete Factory::sInstance;
        Factory::sInstance = nullptr;
    }
};

struct PhysicsRuntime
{
    explicit PhysicsRuntime(uint threads)
        : automatic_threads(threads == 0), temp_allocator(32 * 1024 * 1024),
          job_system(cMaxPhysicsJobs, cMaxPhysicsBarriers, max(1u, threads))
    {
        physics.Init(65536, 0, 65536, 10240, bp_layer, obj_vs_bp, obj_vs_obj);
        auto settings = physics.GetPhysicsSettings();
        settings.mSpeculativeContactDistance = 0;
        physics.SetPhysicsSettings(settings);
        physics.SetContactListener(&contact_listener);
    }

    void ConfigureCatalog(size_t count)
    {
        if (!automatic_threads) return;
        const uint cores = max(1u, thread::hardware_concurrency());
        const uint workers = clamp(uint((count + 511) / 512), 1u, max(1u, cores - 1));
        if (uint(job_system.GetMaxConcurrency() - 1) != workers)
            job_system.SetNumThreads(int(workers));
    }

    bool automatic_threads;
    TempAllocatorImpl temp_allocator;
    JobSystemThreadPool job_system;
    BPLayerInterfaceImpl bp_layer;
    ObjectVsBroadPhaseLayerFilterImpl obj_vs_bp;
    ObjectLayerPairFilterImpl obj_vs_obj;
    CollisionEventListener contact_listener;
    PhysicsSystem physics;
};

struct SphereSweep
{
    double fraction;
    bool started_in_contact;
    bool ends_in_contact;
};

// Narrow phase shared by the query service and the binary stream. Both ends
// are centers of A relative to B, evaluated at the same two simulation times.
static SphereSweep CastRelativeSpheres(float radius_a, float radius_b, DVec3Arg from, DVec3Arg to)
{
    SphereShape moving(radius_a), other(radius_b);
    const double radius = double(radius_a) + radius_b;
    auto overlaps = [&](DVec3Arg offset) {
        for (uint axis = 0; axis < 3; ++axis)
            if (abs(offset[axis]) > radius) return false;
        AnyHitCollisionCollector<CollideShapeCollector> hit;
        CollisionDispatch::sCollideShapeVsShape(&moving, &other, Vec3::sOne(), Vec3::sOne(),
            Mat44::sTranslation(Vec3(offset)), Mat44::sIdentity(), {}, {}, {}, hit);
        return hit.HadHit();
    };
    const bool at_end = overlaps(to);
    if (overlaps(from)) return {0, true, at_end};

    // Jolt's local shape cast uses floats. Clip long paths in double to a
    // conservative box around the target before converting to that frame.
    const DVec3 delta = to - from;
    double lo = 0, hi = 1;
    for (uint axis = 0; axis < 3; ++axis)
    {
        const double bound = 2 * radius;
        if (delta[axis] == 0)
        {
            if (abs(from[axis]) > bound) return {-1, false, false};
            continue;
        }
        double t0 = (-bound - from[axis]) / delta[axis];
        double t1 = (bound - from[axis]) / delta[axis];
        if (t0 > t1) swap(t0, t1);
        lo = max(lo, t0);
        hi = min(hi, t1);
        if (lo > hi) return {-1, false, false};
    }
    auto point = [&](double t) -> Vec3 {
        if (t == 0) return Vec3(from);
        if (t == 1) return Vec3(to);
        return Vec3(float(fma(t, delta.GetX(), from.GetX())),
                    float(fma(t, delta.GetY(), from.GetY())),
                    float(fma(t, delta.GetZ(), from.GetZ())));
    };
    const Vec3 start = point(lo), direction = point(hi) - start;
    if (direction.LengthSq() > 0)
    {
        ShapeCast cast(&moving, Vec3::sOne(), Mat44::sTranslation(start), direction);
        ClosestHitCollisionCollector<CastShapeCollector> hit;
        CollisionDispatch::sCastShapeVsShapeLocalSpace(cast, {}, &other, Vec3::sOne(),
            ShapeFilter(), Mat44::sIdentity(), {}, {}, hit);
        if (hit.HadHit())
            return {fma(double(hit.mHit.mFraction), hi - lo, lo), false, at_end};
    }
    return {at_end ? 1.0 : -1.0, false, at_end};
}

static int RunEncounterQueries()
{
    JoltFoundation foundation;
    cout << "CDE2-JOLT-CAST-1" << endl;
    float a, b;
    double sx, sy, sz, ex, ey, ez;
    while (cin >> a >> b >> sx >> sy >> sz >> ex >> ey >> ez)
    {
        if (!(a > 0 && b > 0) || !isfinite(a) || !isfinite(b) || !isfinite(sx) ||
            !isfinite(sy) || !isfinite(sz) || !isfinite(ex) || !isfinite(ey) || !isfinite(ez))
            throw runtime_error("Invalid encounter sphere");
        const auto hit = CastRelativeSpheres(a, b, DVec3(sx, sy, sz), DVec3(ex, ey, ez));
        cout << setprecision(17) << hit.fraction << ' ' << hit.ends_in_contact << endl;
    }
    return cin.eof() ? 0 : 1;
}

// The binary pipe uses little-endian IEEE doubles, independently of the host.
template<class T>
static T EncounterLittleEndian(T value)
{
    const uint16_t one = 1;
    if (*reinterpret_cast<const unsigned char *>(&one) != 1) {
        auto *bytes = reinterpret_cast<unsigned char *>(&value);
        reverse(bytes, bytes + sizeof(value));
    }
    return value;
}

static void WriteEncounterRecord(uint32_t a, uint32_t b, double fraction, uint32_t ends)
{
    char bytes[20];
    a = EncounterLittleEndian(a);
    b = EncounterLittleEndian(b);
    fraction = EncounterLittleEndian(fraction);
    ends = EncounterLittleEndian(ends);
    memcpy(bytes, &a, 4);
    memcpy(bytes + 4, &b, 4);
    memcpy(bytes + 8, &fraction, 8);
    memcpy(bytes + 16, &ends, 4);
    if (!cout.write(bytes, sizeof(bytes)))
        throw runtime_error("Cannot write encounter result");
}

static void QueryEncounterPair(uint32_t a, uint32_t b, double radius_a, double radius_b,
                               DVec3Arg from, DVec3Arg to)
{
    // Keep the FP64 relative-box rejection before narrowing radii to Jolt floats.
    const double extent = radius_a + radius_b;
    for (unsigned axis = 0; axis < 3; ++axis) {
        if (min(from[axis], to[axis]) > extent || max(from[axis], to[axis]) < -extent) return;
        if (!isfinite(from[axis]) || !isfinite(to[axis]))
            throw runtime_error("Non-finite relative encounter geometry");
    }
    if (!(radius_a > 0 && radius_b > 0) ||
        radius_a > numeric_limits<float>::max() || radius_b > numeric_limits<float>::max() ||
        float(radius_a) == 0 || float(radius_b) == 0)
        throw runtime_error("Invalid encounter sphere radius");
    const auto hit = CastRelativeSpheres(float(radius_a), float(radius_b), from, to);
    if (hit.fraction >= 0) WriteEncounterRecord(a, b, hit.fraction, hit.ends_in_contact);
}

static int RunEncounterFrames()
{
    using cde2_encounter::SpherePath;
    static_assert(sizeof(double) == 8 && numeric_limits<double>::is_iec559);
    static_assert(sizeof(SpherePath) == 7 * sizeof(double));
    constexpr uint32_t marker = numeric_limits<uint32_t>::max();
    constexpr uint32_t max_bodies = 65536; // Same roster limit as the live Jolt stream.
#ifdef _WIN32
    if (_setmode(_fileno(stdin), _O_BINARY) == -1 || _setmode(_fileno(stdout), _O_BINARY) == -1)
        throw runtime_error("Cannot open binary encounter pipes");
#endif
    ios::sync_with_stdio(false);
    cin.tie(nullptr);
    JoltFoundation foundation(true);
    cout.write("CDE2ENC1", 8).flush();
    cde2_encounter::BroadPhase broad_phase;
    vector<SpherePath> bodies;
    for (;;) {
        uint32_t count;
        if (!cin.read(reinterpret_cast<char *>(&count), sizeof(count))) {
            if (cin.eof() && cin.gcount() == 0) return 0;
            throw runtime_error("Truncated encounter frame header");
        }
        count = EncounterLittleEndian(count);
        uint64_t candidates = 1;
        if (count == marker) {
            array<double, 8> pair;
            if (!cin.read(reinterpret_cast<char *>(pair.data()), sizeof(pair)))
                throw runtime_error("Truncated encounter pair");
            for (auto &x : pair) {
                x = EncounterLittleEndian(x);
                if (!isfinite(x)) throw runtime_error("Non-finite encounter pair");
            }
            QueryEncounterPair(0, 1, pair[0], pair[1], DVec3(pair[2], pair[3], pair[4]),
                               DVec3(pair[5], pair[6], pair[7]));
        } else {
            if (count > max_bodies) throw runtime_error("Encounter roster exceeds 65536 bodies");
            bodies.resize(count);
            if (count && !cin.read(reinterpret_cast<char *>(bodies.data()), count * sizeof(SpherePath)))
                throw runtime_error("Truncated encounter frame");
            for (auto &body : bodies) {
                body.radius = EncounterLittleEndian(body.radius);
                if (!isfinite(body.radius) || body.radius < 0) throw runtime_error("Invalid encounter radius");
                for (unsigned axis = 0; axis < 3; ++axis) {
                    body.start[axis] = EncounterLittleEndian(body.start[axis]);
                    body.end[axis] = EncounterLittleEndian(body.end[axis]);
                    if (!isfinite(body.start[axis]) || !isfinite(body.end[axis]))
                        throw runtime_error("Non-finite encounter position");
                }
            }
            auto heartbeat = chrono::steady_clock::now();
            candidates = broad_phase.visit_candidates(bodies, [&](uint32_t a, uint32_t b) {
                const auto &first = bodies[a], &second = bodies[b];
                auto relative = [](const auto &p, const auto &q) {
                    return DVec3(p[0] - q[0], p[1] - q[1], p[2] - q[2]);
                };
                QueryEncounterPair(a, b, first.radius, second.radius,
                                   relative(first.start, second.start), relative(first.end, second.end));
            }, [&] {
                const auto now = chrono::steady_clock::now();
                if (now - heartbeat >= chrono::seconds(1)) {
                    heartbeat = now;
                    WriteEncounterRecord(marker, 0, 0, 0);
                    cout.flush();
                }
            });
        }
        WriteEncounterRecord(marker, marker, 0, 0);
        const auto wire_count = EncounterLittleEndian(candidates);
        if (!cout.write(reinterpret_cast<const char *>(&wire_count), sizeof(wire_count)).flush())
            throw runtime_error("Cannot finish encounter frame");
    }
}

struct RailCollisionGeometry
{
    vector<double> radii;
    double rail_units_per_jolt_unit = 1;

    RailCollisionGeometry(const vector<BodyDesc> &bodies, double radius_factor)
    {
        set<int> planet_centers;
        for (const auto &body : bodies)
            if (body.radius > 0 && body.planet_target > 9) planet_centers.insert(body.planet_target);
        double smallest = numeric_limits<double>::infinity();
        for (const auto &body : bodies)
        {
            const double radius = body.radius * radius_factor;
            if (!isfinite(radius) || body.radius < 0 || (body.radius > 0 && radius == 0))
                throw runtime_error("Invalid Rail collision radius for " + body.id);
            const int target = body.planet_target;
            const bool duplicate_surface = target > 0 && target <= 9 && planet_centers.count(target * 100 + 99);
            const double collision_radius = duplicate_surface ? 0.0 : radius;
            radii.push_back(collision_radius);
            if (collision_radius > 0) smallest = min(smallest, collision_radius);
        }
        // A common display scale cancels from the contact condition. Keep the
        // smallest sphere near unit size without rounding its surface in double.
        if (isfinite(smallest)) rail_units_per_jolt_unit = scalbn(1.0, ilogb(smallest));
        for (double &radius : radii) radius /= rail_units_per_jolt_unit;
    }
};

static void RemoveAndDestroyBody(BodyInterface &physics, BodyID id)
{
    physics.RemoveBody(id);
    physics.DestroyBody(id);
}

static int FindBodyIndex(const vector<BodyDesc> &bodies, const string &name)
{
    if (name.empty())
        return -1;
    string wanted = ToLower(name);
    for (size_t i = 0; i < bodies.size(); ++i)
    {
        if (ToLower(bodies[i].id) == wanted || ToLower(bodies[i].display_name) == wanted)
            return (int)i;
    }
    return -1;
}

static RVec3 ToJoltPosition(const RailState &state, const RailState *origin, double rail_units_per_jolt_unit)
{
    double ox = origin ? origin->x : 0.0;
    double oy = origin ? origin->y : 0.0;
    double oz = origin ? origin->z : 0.0;
    return RVec3((state.x - ox) / rail_units_per_jolt_unit,
                 (state.y - oy) / rail_units_per_jolt_unit,
                 (state.z - oz) / rail_units_per_jolt_unit);
}

struct SweptBounds { DVec3 low, high; size_t slot; };

struct RailBegin
{
    long double time;
    SourceIndexPair pair;
    double depth = 0;
    bool operator<(const RailBegin &other) const
    {
        return time == other.time ? pair < other.pair : time < other.time;
    }
};

// A sorted sweep keeps separate active lists. A surface visits only flight
// objects. Even overlapping planetary bounds never generate a surface pair.
class RailContactQuery
{
public:
    RailContactQuery(const vector<BodyDesc> &bodies, double radius_factor)
        : mBodies(bodies), mGeometry(bodies, radius_factor)
    {
        for (size_t i = 0; i < bodies.size(); ++i)
            if (bodies[i].spacecraft && mGeometry.radii[i] > 0) enabled = true;
        if (!enabled) return;
        mShapes.resize(bodies.size());
        for (size_t i = 0; i < bodies.size(); ++i) {
            if (mGeometry.radii[i] <= 0) continue;
            const float radius = nextafterf(float(mGeometry.radii[i]), numeric_limits<float>::infinity());
            if (!isfinite(radius)) throw runtime_error("Rail sphere exceeds Jolt range: " + bodies[i].id);
            mShapes[i] = new SphereShape(radius);
        }
    }

    // (start, end] for motion, or a point query when start == end. For an
    // appended catalog only pairs involving a newly introduced slot can begin.
    void Collect(double start, double end, const vector<RailState> &left, const vector<RailState> &right,
                 size_t known_slots, int origin, vector<RailBegin> &events)
    {
        if (!enabled) return;
        const double h = end - start;
        const RailState *base = origin >= 0 ? &left[size_t(origin)] : nullptr;
        mBounds.clear();
        DVec3 min_center = DVec3::sReplicate(numeric_limits<double>::max()), max_center = -min_center;
        for (size_t i = 0; i < left.size(); ++i) {
            if (!mShapes[i]) continue;
            const auto &a = left[i], &b = right[i];
            const DVec3 p0 = ToJoltPosition(a, base, 1), p1 = ToJoltPosition(b, base, 1);
            DVec3 low = DVec3::sMin(p0,p1), high = DVec3::sMax(p0,p1);
            if (mBodies[i].hermite && h > 0) {
                // A cubic Bezier stays inside the hull of its four controls.
                const DVec3 c1 = p0 + DVec3(a.vx,a.vy,a.vz)*(h/3);
                const DVec3 c2 = p1 - DVec3(b.vx,b.vy,b.vz)*(h/3);
                low = DVec3::sMin(low, DVec3::sMin(c1,c2));
                high = DVec3::sMax(high, DVec3::sMax(c1,c2));
            }
            const DVec3 pad = DVec3::sReplicate(Radius(i)) +
                DVec3::sMax(low.Abs(), high.Abs())*(8*numeric_limits<double>::epsilon());
            mBounds.push_back({low - pad, high + pad, i});
            min_center = DVec3::sMin(min_center, p0);
            max_center = DVec3::sMax(max_center, p0);
        }
        const DVec3 spread = max_center - min_center;
        uint axis = spread[1] > spread[0] ? 1 : 0;
        if (spread[2] > spread[axis]) axis = 2;
        sort(mBounds.begin(), mBounds.end(), [axis](const auto &a, const auto &b) {return a.low[axis] < b.low[axis];});
        mShips.clear();
        mSurfaces.clear();
        for (const auto &box : mBounds) {
            auto visit = [&](vector<const SweptBounds *> &active) {
                size_t live = 0;
                for (const auto *other : active) {
                    if (other->high[axis] < box.low[axis]) continue;
                    active[live++] = other;
                    if ((box.slot < known_slots && other->slot < known_slots) ||
                        DVec3::sGreater(box.low, other->high).TestAnyTrue() ||
                        DVec3::sGreater(other->low, box.high).TestAnyTrue()) continue;
                    CollectPair(box.slot, other->slot, start, end, left, right, events);
                }
                active.resize(live);
            };
            visit(mShips);
            if (mBodies[box.slot].spacecraft) {
                visit(mSurfaces);
                mShips.push_back(&box);
            } else mSurfaces.push_back(&box);
        }
        sort(events.begin(), events.end());
    }

    void CaptureDepths(vector<RailBegin> &events, const vector<RailState> &states) const
    {
        // Only the last passage of a pair can still be in progress at capture.
        set<SourceIndexPair> seen;
        for (auto it = events.rbegin(); it != events.rend(); ++it) {
            if (!seen.insert(it->pair).second) continue;
            const auto [a,b] = it->pair;
            const auto &p = states[a], &q = states[b];
            const long double d = hypot(static_cast<long double>(p.x)-q.x,
                                        static_cast<long double>(p.y)-q.y, static_cast<long double>(p.z)-q.z);
            it->depth = double(max(0.L, static_cast<long double>(Radius(a)) + Radius(b) - d));
        }
    }

    bool enabled = false;

private:
    double Radius(size_t i) const { return mGeometry.radii[i] * mGeometry.rail_units_per_jolt_unit; }

    void CollectPair(size_t a, size_t b, double start, double end, const vector<RailState> &left,
                     const vector<RailState> &right, vector<RailBegin> &events) const
    {
        const double h = end - start;
        const long double radius = static_cast<long double>(Radius(a)) + Radius(b);
        auto confirm = [&](long double u, const cde2_rail::contact::Point &p) {
            const double units = mGeometry.rail_units_per_jolt_unit;
            const Vec3 offset(float(p[0]/units), float(p[1]/units), float(p[2]/units));
            AnyHitCollisionCollector<CollideShapeCollector> hit;
            CollisionDispatch::sCollideShapeVsShape(mShapes[a], mShapes[b], Vec3::sOne(), Vec3::sOne(),
                Mat44::sTranslation(offset), Mat44::sIdentity(), {}, {}, {}, hit);
            if (hit.HadHit()) events.push_back({u == 1 ? end : start + u*h, minmax(a,b)});
        };
        if (h == 0) {
            const auto &p = left[a], &q = left[b];
            const cde2_rail::contact::Point delta = {static_cast<long double>(p.x)-q.x,
                static_cast<long double>(p.y)-q.y, static_cast<long double>(p.z)-q.z};
            if (cde2_rail::contact::dot(delta, delta) <= radius*radius) confirm(0, delta);
            return;
        }
        const cde2_rail::contact::RelativeCurve curve(left[a], left[b], right[a], right[b],
                                                       h, mBodies[a].hermite, mBodies[b].hermite);
        cde2_rail::contact::visit_entries(curve, radius, confirm);
    }
    const vector<BodyDesc> &mBodies;
    RailCollisionGeometry mGeometry;
    vector<RefConst<Shape>> mShapes;
    vector<SweptBounds> mBounds;
    vector<const SweptBounds *> mShips, mSurfaces;
};

class RailContactSweep
{
public:
    RailContactSweep(RailEphemerisProvider &rails, RailContactQuery &query, int origin)
        : mRails(rails), mQuery(query), mOrigin(origin) {}

    void Collect(double from, double to, vector<RailBegin> &out)
    {
        if (!mQuery.enabled) return;
        if (!mStarted) {
            mStarted = true;
            const auto pose = mRails.Sample(to);
            mQuery.Collect(to, to, pose, pose, 0, mOrigin, out);
        }
        while (from < to) {
            if (from >= mEnd) {
                const auto span = mRails.SpanAt(from);
                if (!span) break;
                mEnd = span->end;
                mEvents.clear();
                mQuery.Collect(span->start, span->end, span->left, span->right, 0, mOrigin, mEvents);
                mNext = 0;
                while (mNext < mEvents.size() && mEvents[mNext].time <= from) ++mNext;
            }
            while (mNext < mEvents.size() && mEvents[mNext].time <= to)
                out.push_back(mEvents[mNext++]);
            from = mEnd;
        }
        if (!out.empty()) mQuery.CaptureDepths(out, mRails.Sample(to));
    }

private:
    RailEphemerisProvider &mRails;
    RailContactQuery &mQuery;
    int mOrigin;
    bool mStarted = false;
    double mEnd = -numeric_limits<double>::infinity();
    size_t mNext = 0;
    vector<RailBegin> mEvents;
};

// Local pipe from the Rail streamer. Catalogs are infrequent. Each following
// pose is one contiguous (N,6) little-endian float64 block in Rail units.
static int RunRailFlightContacts()
{
    ios::sync_with_stdio(false);
    cin.tie(nullptr);
    JoltFoundation foundation;
    vector<BodyDesc> bodies;
    vector<StreamBody> names;
    unique_ptr<RailContactQuery> query;
    vector<RailState> previous, current;
    vector<RailBegin> events;
    double previous_time = 0;
    bool catalog_pending = false;
    uint64_t step = 0;
    auto read = [](void *data, size_t bytes) {
        if (!cin.read(static_cast<char *>(data), streamsize(bytes)))
            throw runtime_error("Truncated Rail flight contact record");
    };
    for (int kind; (kind = cin.get()) != EOF;) {
        if (kind == 'C') {
            uint32_t size;
            read(&size, sizeof(size));
            if (!size || size > 16*1024*1024 || catalog_pending)
                throw runtime_error("Invalid Rail flight catalog");
            string raw(size, '\0');
            read(raw.data(), size);
            const auto catalog = cde2_rail::JsonParser(raw).parse();
            if (catalog.kind != 'a' || catalog.array.empty() || catalog.array.size() > 65536 ||
                catalog.array.size() < bodies.size()) throw runtime_error("Invalid Rail flight catalog size");
            vector<BodyDesc> next;
            set<string> ids;
            for (const auto &obj : catalog.array) {
                const auto &policy = obj.at("interpolation").string();
                if (policy != "linear-v1" && policy != "hermite-v1")
                    throw runtime_error("Unknown Rail flight interpolation");
                auto body = RailBody(obj, policy == "hermite-v1");
                if (body.id.empty() || any_of(body.id.begin(), body.id.end(), [](unsigned char c){return c < 32;}) ||
                    !ids.insert(body.id).second) throw runtime_error("Invalid Rail flight body ID");
                if (next.size() < bodies.size()) {
                    const auto &old = bodies[next.size()];
                    if (body.id != old.id || body.radius != old.radius || body.spacecraft != old.spacecraft ||
                        body.planet_target != old.planet_target || body.hermite != old.hermite)
                        throw runtime_error("Rail flight catalog must preserve existing slots");
                } else {
                    StreamBody identity{};
                    identity.name = body.id;
                    names.push_back(std::move(identity));
                }
                next.push_back(std::move(body));
            }
            bodies.swap(next);
            query = make_unique<RailContactQuery>(bodies, 1.0);
            current.resize(bodies.size());
            catalog_pending = true;
            continue;
        }
        if ((kind != 'S' && kind != 'R') || !query) throw runtime_error("Invalid Rail flight record");
        double time;
        read(&time, sizeof(time));
        read(current.data(), current.size()*sizeof(RailState));
        if (!isfinite(time)) throw runtime_error("Invalid Rail flight time");
        for (const auto &p : current)
            if (!isfinite(p.x) || !isfinite(p.y) || !isfinite(p.z) ||
                !isfinite(p.vx) || !isfinite(p.vy) || !isfinite(p.vz))
                throw runtime_error("Invalid Rail flight state");
        events.clear();
        if (kind == 'R' || previous.empty())
            query->Collect(time, time, current, current, 0, 0, events);
        else if (catalog_pending || time == previous_time) {
            if (time != previous_time) throw runtime_error("Rail catalog needs a same-time baseline");
            if (catalog_pending) query->Collect(time, time, current, current, previous.size(), 0, events);
        } else {
            if (time < previous_time) throw runtime_error("Backward Rail flight sample without reset");
            query->Collect(previous_time, time, previous, current, 0, 0, events);
        }
        ++step;
        if (!events.empty()) query->CaptureDepths(events, current);
        for (const auto &event : events)
            EmitCollisionBegin(event.pair, time, step, &names, double(event.time), event.depth);
        previous.swap(current);
        current.resize(bodies.size());
        previous_time = time;
        catalog_pending = false;
    }
    if (catalog_pending || !cin.eof()) throw runtime_error("Incomplete Rail flight stream");
    return 0;
}

static int RunRailMode(const Options &options)
{
    // Explicit diagnostic only. Keep pacing and physics identical with logging off.
    ofstream timing_log;
    if (!options.timing_log.empty())
    {
        auto path = filesystem::u8path(options.timing_log);
        if (filesystem::exists(path))
            throw runtime_error("Timing log already exists");
        timing_log.exceptions(ios::failbit | ios::badbit);
        timing_log.open(path);
        timing_log << "step,sim_time,begin_monotonic_s,end_monotonic_s,physics_ms,work_ms\n";
        timing_log << setprecision(17);
    }
    RailEphemerisProvider rails(options.rails_path);
    rails.RequireCoverage(0,options.duration_seconds>=0?options.duration_seconds:rails.Duration());
    optional<JoltFoundation> foundation;
    if (any_of(rails.Bodies().begin(), rails.Bodies().end(),
               [](const BodyDesc &body) { return body.spacecraft && body.radius > 0; }))
        foundation.emplace();

    const double radius_factor = options.radius_scale.value_or(options.position_scale) / options.position_scale;
    if (!isfinite(radius_factor) || radius_factor <= 0)
        throw runtime_error("Invalid Rail radius to position scale ratio");
    RailContactQuery query(rails.Bodies(), radius_factor);

    int origin_index = FindBodyIndex(rails.Bodies(), options.origin_body);
    double duration = options.duration_seconds >= 0.0 ? min(options.duration_seconds, rails.Duration()) : rails.Duration();

    cout << "[JoltConsumer] Rail mode"
         << " bodies=" << rails.Bodies().size()
         << " duration=" << duration
         << " physics_dt=" << options.physics_dt
         << " time_scale=" << options.time_scale
         << " threads=" << max(1u, options.threads)
         << " collision_steps=" << options.collision_steps
         << " origin=" << (origin_index >= 0 ? rails.Bodies()[(size_t)origin_index].display_name : string("none"))
         << endl;

    RailContactSweep sweep(rails, query, origin_index);

    vector<RailBegin> begins;
    RuntimeTiming timing(options.time_scale, options.physics_dt);
    StartControlThread(options.control_port, timing);
    auto wall_start = chrono::steady_clock::now();
    double sim_time = 0.0, previous_time = 0.0;
    uint64_t step_count = 0;
    uint64_t pacing_step_count = 0;
    uint64_t seen_timing_version = timing.version.load();

    while (sim_time <= duration)
    {
        if (timing.paused.load())
        {
            seen_timing_version = timing.version.load();
            wall_start = chrono::steady_clock::now();
            pacing_step_count = 0;
            this_thread::sleep_for(chrono::milliseconds(50));
            continue;
        }
        uint64_t timing_version = timing.version.load();
        if (timing_version != seen_timing_version)
        {
            seen_timing_version = timing_version;
            wall_start = chrono::steady_clock::now();
            pacing_step_count = 0;
        }
        auto step_begin = timing_log.is_open() ? chrono::steady_clock::now() : chrono::steady_clock::time_point{};
        double scale = timing.time_scale.load();
        const uint substeps = step_count == 0 ? 1 : options.collision_steps;
        chrono::duration<double, milli> physics_time{};
        ++step_count;
        double substep_start = previous_time;
        for (uint substep = 1; query.enabled && substep <= substeps; ++substep)
        {
            const double fraction = double(substep) / substeps;
            const double sample_time = substep == substeps ? sim_time : fma(fraction, sim_time - previous_time, previous_time);
            begins.clear();
            auto physics_begin = timing_log.is_open() ? chrono::steady_clock::now() : chrono::steady_clock::time_point{};
            sweep.Collect(substep_start, sample_time, begins);
            if (timing_log.is_open()) physics_time += chrono::steady_clock::now() - physics_begin;
            substep_start = sample_time;
            for (const auto &begin : begins)
                EmitCollisionBegin(begin.pair, sample_time, step_count, nullptr, double(begin.time), begin.depth);
        }

        previous_time = sim_time;
        if (timing_log.is_open())
        {
            auto step_end = chrono::steady_clock::now();
            timing_log << step_count << ',' << sim_time << ','
                       << chrono::duration<double>(step_begin.time_since_epoch()).count() << ','
                       << chrono::duration<double>(step_end.time_since_epoch()).count() << ','
                       << physics_time.count() << ','
                       << chrono::duration<double, milli>(step_end - step_begin).count() << '\n';
            if (step_count % 600 == 0)
                timing_log.flush();
        }
        if (step_count % 600 == 0)
            cout << "[JoltConsumer] sim_time=" << sim_time << " steps=" << step_count << endl;

        if (sim_time >= duration) break;
        const double next_time = min(duration, sim_time + options.physics_dt * scale);
        if (next_time <= sim_time) throw runtime_error("Rail physics step cannot advance simulation time");
        sim_time = next_time;
        if (options.realtime)
        {
            ++pacing_step_count;
            auto desired = chrono::duration<double>(pacing_step_count * options.physics_dt);
            auto elapsed = chrono::duration<double>(chrono::steady_clock::now() - wall_start);
            if (elapsed < desired)
                this_thread::sleep_for(desired - elapsed);
        }
    }

    cout << "[JoltConsumer] Rail mode done. steps=" << step_count << endl;
    return 0;
}

static SOCKET AcceptClient(uint16_t port)
{
#ifdef _WIN32
    WSADATA wsa;
    if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0)
        throw runtime_error("WSAStartup failed");
#endif

    SOCKET server_sock = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (server_sock == INVALID_SOCKET)
        throw runtime_error("Failed to create socket");

    int opt = 1;
    setsockopt(server_sock, SOL_SOCKET, SO_REUSEADDR, (const char *)&opt, sizeof(opt));

    sockaddr_in addr = {};
    addr.sin_family = AF_INET;
    // Trajectory input is a same-host runtime channel.  Binding loopback is
    // deliberate on both Windows and Linux/WSL; remote exposure requires a
    // separately authenticated bridge rather than this binary protocol.
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = htons(port);

    if (::bind(server_sock, (sockaddr *)&addr, sizeof(addr)) == SOCKET_ERROR)
    {
        closesocket(server_sock);
        throw runtime_error("Bind failed");
    }
    if (listen(server_sock, 1) == SOCKET_ERROR)
    {
        closesocket(server_sock);
        throw runtime_error("Listen failed");
    }

    cout << "[JoltConsumer] Waiting for stream on 127.0.0.1:" << port << " ..." << endl;
    sockaddr_in client_addr = {};
    socklen_t client_len = sizeof(client_addr);
    SOCKET client_sock = accept(server_sock, (sockaddr *)&client_addr, &client_len);
    closesocket(server_sock);
    if (client_sock == INVALID_SOCKET)
        throw runtime_error("Accept failed");
    cout << "[JoltConsumer] Client connected." << endl;
    return client_sock;
}

// A live catalog takes effect with its next complete snapshot. Surviving
// bodies retain their Jolt handles and therefore their contact history.
static bool ReadLiveCatalog(SOCKET sock, vector<StreamBody> &catalog)
{
    uint32_t count;
    if (!ReadAll(sock, (char *)&count, sizeof(count)) || count > 65536) return false;
    catalog.resize(count);
    set<string> names;
    size_t name_bytes = 0;
    for (auto &body : catalog)
    {
        uint16_t length;
        if (!ReadAll(sock, (char *)&length, sizeof(length)) || length == 0 ||
            !ReadAll(sock, (char *)&body.radius, sizeof(body.radius)) ||
            !isfinite(body.radius) || body.radius <= 0) return false;
        name_bytes += length;
        if (name_bytes > 16 * 1024 * 1024) return false;
        body.name.resize(length);
        if (!ReadAll(sock, body.name.data(), length) ||
            any_of(body.name.begin(), body.name.end(), [](unsigned char c) { return c < 0x20; }) ||
            !names.insert(body.name).second) return false;
    }
    return true;
}

static void ApplyLiveCatalog(BodyInterface &physics, vector<StreamBody> &current,
                             vector<StreamBody> &next, const vector<ParticleStateF64> &snapshot)
{
    map<string, size_t> slots;
    for (size_t i = 0; i < next.size(); ++i) slots.emplace(next[i].name, i);
    for (const auto &old : current)
    {
        auto it = slots.find(old.name);
        if (it == slots.end())
        {
            RemoveAndDestroyBody(physics, old.id);
        }
        else
        {
            auto &retained = next[it->second];
            retained.id = old.id;
            physics.SetUserData(old.id, it->second);
            if (retained.radius != old.radius)
                physics.SetShape(old.id, new SphereShape(retained.radius), false, EActivation::Activate);
            retained.position = old.position;
            retained.sampled = old.sampled && retained.radius == old.radius;
        }
    }
    for (size_t i = 0; i < next.size(); ++i)
    {
        auto &body = next[i];
        if (!body.id.IsInvalid()) continue;
        const auto &p = snapshot[i];
        BodyCreationSettings settings(new SphereShape(body.radius), RVec3(p.x, p.y, p.z),
                                      Quat::sIdentity(), EMotionType::Kinematic, Layers::MOVING);
        settings.mUserData = i;
        settings.mCollideKinematicVsNonDynamic = true;
        body.id = physics.CreateAndAddBody(settings, EActivation::Activate);
        if (body.id.IsInvalid()) throw runtime_error("Jolt could not create streamed body " + body.name);
    }
    current.swap(next);
    next.clear();
}

static void FindSweptBegins(const vector<StreamBody> &bodies, map<SourceIndexPair, double> &fractions)
{
    struct Bounds { DVec3 low, high; size_t slot; };
    vector<Bounds> bounds;
    bounds.reserve(bodies.size());
    DVec3 low = DVec3::sReplicate(numeric_limits<double>::max()), high = -low;
    bool moved = false;
    for (size_t i = 0; i < bodies.size(); ++i)
    {
        const auto &body = bodies[i];
        if (!body.sampled) continue; // No path before the body's first pose or across a resize.
        const DVec3 r = DVec3::sReplicate(body.radius);
        bounds.push_back({DVec3::sMin(body.previous, body.position) - r,
                          DVec3::sMax(body.previous, body.position) + r, i});
        low = DVec3::sMin(low, body.position);
        high = DVec3::sMax(high, body.position);
        moved |= body.previous != body.position;
    }
    if (!moved || bounds.size() < 2) return;
    const DVec3 spread = high - low;
    uint axis = spread[1] > spread[0] ? 1 : 0;
    if (spread[2] > spread[axis]) axis = 2;
    sort(bounds.begin(), bounds.end(), [axis](const Bounds &a, const Bounds &b) {
        return a.low[axis] < b.low[axis];
    });
    for (size_t i = 0; i < bounds.size(); ++i)
    {
        const Bounds &a = bounds[i];
        for (size_t j = i + 1; j < bounds.size(); ++j)
        {
            const Bounds &b = bounds[j];
            if (b.low[axis] > a.high[axis]) break;
            if (DVec3::sGreater(a.low, b.high).TestAnyTrue() ||
                DVec3::sGreater(b.low, a.high).TestAnyTrue()) continue;
            const auto &first = bodies[a.slot];
            const auto &second = bodies[b.slot];
            const DVec3 from = first.previous - second.previous;
            const DVec3 to = first.position - second.position;
            if (from == to) continue;
            const auto hit = CastRelativeSpheres(first.radius, second.radius, from, to);
            if (hit.fraction >= 0 && !hit.started_in_contact)
                fractions.emplace(minmax(a.slot, b.slot), hit.fraction);
        }
    }
}

static int RunStreamMode(const Options &options)
{
    SOCKET client_sock = AcceptClient(options.port);

    JoltFoundation foundation;
    PhysicsRuntime runtime(options.threads);
    vector<StreamBody> bodies, pending_catalog;
    bool live = false, catalog_pending = false;
    BodyInterface &body_interface = runtime.physics.GetBodyInterface();

    double prev_time = 0.0;
    bool first_snapshot = true;
    uint32_t snapshot_count = 0;
    bool running = true;
    bool received_end = false;
    vector<ParticleStateF64> snapshot;
    vector<ParticleState> legacy_snapshot;
    bool legacy_catalog = false;
    RuntimeTiming timing(options.time_scale, options.physics_dt);
    StartControlThread(options.control_port, timing);

    while (running)
    {
        uint32_t magic = 0;
        if (!ReadAll(client_sock, (char *)&magic, sizeof(magic)))
            break;
        const bool discontinuity = magic == MAGIC_DISCONTINUITY;
        if (discontinuity && (!ReadAll(client_sock, (char *)&magic, sizeof(magic)) ||
            (magic != MAGIC_SNAPSHOT && magic != MAGIC_SNAPSHOT_F64)))
            break;

        switch (magic)
        {
        case MAGIC_CREATE_BODIES:
        {
            uint32_t n_bodies = 0;
            if (live || legacy_catalog || !first_snapshot ||
                !ReadAll(client_sock, (char *)&n_bodies, sizeof(n_bodies)) || n_bodies > 65536)
            {
                running = false;
                break;
            }
            legacy_catalog = true;
            runtime.ConfigureCatalog(n_bodies);
            cout << "[JoltConsumer] Creating " << n_bodies << " streamed kinematic bodies..." << endl;
            bodies.reserve(n_bodies);

            for (uint32_t i = 0; i < n_bodies; ++i)
            {
                uint16_t name_len = 0;
                float radius = 0.0f, mass = 0.0f;
                if (!ReadAll(client_sock, (char *)&name_len, sizeof(name_len)) ||
                    !ReadAll(client_sock, (char *)&radius, sizeof(radius)) ||
                    !ReadAll(client_sock, (char *)&mass, sizeof(mass)))
                {
                    running = false;
                    break;
                }
                string name;
                if (name_len > 0)
                {
                    name.resize(name_len);
                    if (!ReadAll(client_sock, name.data(), name_len))
                    {
                        running = false;
                        break;
                    }
                }

                radius = max(0.001f, radius);
                BodyCreationSettings settings(new SphereShape(radius), RVec3::sZero(), Quat::sIdentity(), EMotionType::Kinematic, Layers::MOVING);
                settings.mUserData = (uint64_t)i;
                settings.mCollideKinematicVsNonDynamic = true;
                bodies.push_back({name, radius, body_interface.CreateAndAddBody(settings, EActivation::Activate)});
                cout << "[JoltConsumer] body " << i << ": " << name << endl;
            }
            break;
        }

        case MAGIC_CATALOG:
            if (catalog_pending || legacy_catalog || (!live && !first_snapshot) ||
                !ReadLiveCatalog(client_sock, pending_catalog))
                running = false;
            else
                live = catalog_pending = true;
            break;

        case MAGIC_SNAPSHOT:
        case MAGIC_SNAPSHOT_F64:
        {
            double snap_time = 0.0;
            uint32_t n_bodies = 0;
            const size_t count = catalog_pending ? pending_catalog.size() : bodies.size();
            if (!ReadAll(client_sock, (char *)&snap_time, sizeof(snap_time)) ||
                !ReadAll(client_sock, (char *)&n_bodies, sizeof(n_bodies)) ||
                !isfinite(snap_time) || n_bodies > count ||
                (live && (magic != MAGIC_SNAPSHOT_F64 || n_bodies != count || (!first_snapshot && snap_time < prev_time))))
            {
                running = false;
                break;
            }

            snapshot.resize(n_bodies);
            if (magic == MAGIC_SNAPSHOT_F64)
            {
                running = ReadAll(client_sock, reinterpret_cast<char *>(snapshot.data()), n_bodies * sizeof(ParticleStateF64));
            }
            else
            {
                legacy_snapshot.resize(n_bodies);
                running = ReadAll(client_sock, reinterpret_cast<char *>(legacy_snapshot.data()), n_bodies * sizeof(ParticleState));
                if (running)
                    transform(legacy_snapshot.begin(), legacy_snapshot.end(), snapshot.begin(), [](const ParticleState &p) {
                        return ParticleStateF64{p.body_index, p.x, p.y, p.z, p.vx, p.vy, p.vz};
                    });
            }
            if (!running) break;
            for (size_t i = 0; i < snapshot.size(); ++i)
            {
                const auto &ps = snapshot[i];
                if (ps.body_index >= count || (live && ps.body_index != i) ||
                    !isfinite(ps.x) || !isfinite(ps.y) || !isfinite(ps.z) ||
                    !isfinite(ps.vx) || !isfinite(ps.vy) || !isfinite(ps.vz))
                {
                    running = false;
                    break;
                }
            }
            if (!running) break;
            if (catalog_pending)
            {
                runtime.ConfigureCatalog(pending_catalog.size());
                ApplyLiveCatalog(body_interface, bodies, pending_catalog, snapshot);
                catalog_pending = false;
            }

            while (timing.paused.load())
                this_thread::sleep_for(chrono::milliseconds(50));
            const bool continuous = !first_snapshot && !discontinuity && snap_time > prev_time;
            const double dt = continuous ? max(options.physics_dt, (snap_time - prev_time) * timing.time_scale.load()) : options.physics_dt;
            for (auto &body : bodies)
                body.previous = body.position; // A missing row in a legacy partial update holds its last pose.
            for (const auto &ps : snapshot)
            {
                auto &body = bodies[ps.body_index];
                body.position = DVec3(ps.x, ps.y, ps.z);
                body_interface.SetPositionAndRotation(body.id, body.position, Quat::sIdentity(), EActivation::Activate);
            }
            map<SourceIndexPair, double> fractions;
            if (continuous)
                FindSweptBegins(bodies, fractions);
            for (const auto &ps : snapshot)
                bodies[ps.body_index].sampled = true;
            if (runtime.physics.Update((float)dt, options.collision_steps, &runtime.temp_allocator,
                                       &runtime.job_system) != EPhysicsUpdateError::None)
            {
                cerr << "[JoltConsumer] Physics update failed at t=" << snap_time << endl;
                running = false;
                break;
            }
            ++snapshot_count;
            for (const auto &begin : runtime.contact_listener.DrainBegins())
                fractions.emplace(begin.first, 1.0); // A cast entering an overlapping endpoint already has an earlier fraction.
            vector<pair<double, SourceIndexPair>> begins;
            for (const auto &[pair, fraction] : fractions)
                begins.emplace_back(fraction, pair);
            sort(begins.begin(), begins.end());
            for (const auto &[fraction, pair] : begins)
                EmitCollisionBegin(pair, snap_time, snapshot_count, live ? &bodies : nullptr,
                    fraction == 1 ? snap_time : fma(fraction, snap_time - prev_time, prev_time));
            prev_time = snap_time;
            first_snapshot = false;
            if (live && snapshot_count == 1)
                cout << "[JoltConsumer] Live collision stream ready." << endl;
            if (snapshot_count % 60 == 0)
                cout << "[JoltConsumer] t=" << snap_time << " (" << snapshot_count << " snapshots)" << endl;
            break;
        }

        case MAGIC_END:
        {
            double end_time = 0.0;
            received_end = !catalog_pending && ReadAll(client_sock, (char *)&end_time, sizeof(end_time)) && isfinite(end_time);
            if (received_end)
                cout << "[JoltConsumer] End frame received at t=" << end_time << endl;
            running = false;
            break;
        }

        default:
            cerr << "[JoltConsumer] Unknown magic: 0x" << hex << magic << dec << endl;
            running = false;
            break;
        }
    }

    for (const auto &body : bodies)
        RemoveAndDestroyBody(body_interface, body.id);
    shutdown(client_sock, SHUT_RDWR);
    closesocket(client_sock);
#ifdef _WIN32
    WSACleanup();
#endif
    if (!received_end)
    {
        cerr << "[JoltConsumer] Incomplete or invalid stream." << endl;
        return 1;
    }
    cout << "[JoltConsumer] Stream mode done." << endl;
    return 0;
}

static void PrintUsage()
{
    cout << "Usage:\n"
         << "  JoltConsumer.exe --port 7777 --time-scale 1\n"
         << "  JoltConsumer.exe --rails data\\rails\\solar_system_de440.trk --physics-dt 0.0166667 --time-scale 3600 --position-scale 1e-11\n"
         << "\nOptions:\n"
         << "  --rails <path>          Run fixed-step rail mode from a CDE2TRK1 or CDE2TRK2 cache.\n"
         << "  --timing-log <path>     New CSV file for rail step diagnostics; opt-in.\n"
         << "  --port <port>           Stream mode TCP port.\n"
         << "  --control-port <port>   Optional localhost runtime timing control port.\n"
         << "  --physics-dt <seconds>  Fixed Jolt timestep for rail mode.\n"
         << "  --time-scale <scale>    Rail seconds per wall/physics second.\n"
         << "  --duration <seconds>    Rail mode duration; default uses cache duration.\n"
         << "  --position-scale <s>    Rail position scale; equal position/radius scales preserve geometry.\n"
         << "  --radius-scale <s>      Rail radius scale; defaults to the position scale.\n"
         << "  --origin-body <id>      Keep this body at local origin.\n"
         << "  --threads <n>           Jolt worker threads.\n"
         << "  --collision-steps <n>   Jolt collision substeps per Update.\n"
         << "  --no-realtime           Run as fast as possible.\n";
}

static Options ParseArgs(int argc, char **argv)
{
    Options options;
    for (int i = 1; i < argc; ++i)
    {
        string arg = argv[i];
        auto need_value = [&](const char *name) -> const char * {
            if (i + 1 >= argc)
                throw runtime_error(string("Missing value for ") + name);
            return argv[++i];
        };

        if (arg == "--help" || arg == "-h")
        {
            PrintUsage();
            exit(0);
        }
        else if (arg == "--rails")
            options.rails_path = need_value("--rails");
        else if (arg == "--timing-log")
            options.timing_log = need_value("--timing-log");
        else if (arg == "--port")
            options.port = (uint16_t)atoi(need_value("--port"));
        else if (arg == "--control-port")
            options.control_port = (uint16_t)atoi(need_value("--control-port"));
        else if (arg == "--physics-dt")
            options.physics_dt = atof(need_value("--physics-dt"));
        else if (arg == "--time-scale")
            options.time_scale = atof(need_value("--time-scale"));
        else if (arg == "--duration")
            options.duration_seconds = atof(need_value("--duration"));
        else if (arg == "--position-scale" || arg == "--radius-scale")
        {
            char *end = nullptr;
            const double scale = strtod(need_value(arg.c_str()), &end);
            if (*end || !isfinite(scale) || scale <= 0)
                throw runtime_error(arg + " must be finite and positive");
            if (arg == "--position-scale") options.position_scale = scale;
            else options.radius_scale = scale;
        }
        else if (arg == "--origin-body")
            options.origin_body = need_value("--origin-body");
        else if (arg == "--threads")
        {
            int value = atoi(need_value("--threads"));
            options.threads = (uint)(value > 1 ? value : 1);
        }
        else if (arg == "--collision-steps")
        {
            int value = atoi(need_value("--collision-steps"));
            options.collision_steps = (uint)(value > 1 ? value : 1);
        }
        else if (arg == "--no-realtime")
            options.realtime = false;
        else
            throw runtime_error("Unknown argument: " + arg);
    }

    if (options.physics_dt <= 0.0)
        throw runtime_error("--physics-dt must be positive");
    if (!options.timing_log.empty() && options.rails_path.empty())
        throw runtime_error("--timing-log requires --rails");
    if (options.time_scale <= 0.0)
        throw runtime_error("--time-scale must be positive");
    return options;
}

int main(int argc, char **argv)
{
    try
    {
        if (argc == 2 && string(argv[1]) == "--encounter-casts")
            return RunEncounterQueries();
        if (argc == 2 && string(argv[1]) == "--encounter-frames")
            return RunEncounterFrames();
        if (argc == 2 && string(argv[1]) == "--rail-flight-contacts")
            return RunRailFlightContacts();
        // Read-only numerical diagnostic before Jolt's display scaling/contact.
        if (argc>=4 && string(argv[1])=="--rail-query") {
            RailEphemerisProvider rails(argv[2]);
            cout << setprecision(17);
            for(int i=3;i<argc;++i) {
                char* end=nullptr;
                double t=strtod(argv[i],&end);
                if(!end || *end) throw runtime_error("Invalid Rail query time");
                auto rows=rails.Sample(t);
                cout << "[";
                for(size_t j=0;j<rows.size();++j) {
                    if(j) cout << ",";
                    const auto& r=rows[j];
                    cout << "[" << r.x << "," << r.y << "," << r.z << "," << r.vx << "," << r.vy << "," << r.vz << "]";
                }
                cout << "]\n";
            }
            return 0;
        }
        Options options = ParseArgs(argc, argv);
        if (!options.rails_path.empty())
            return RunRailMode(options);
        return RunStreamMode(options);
    }
    catch (const exception &exc)
    {
        cerr << "[JoltConsumer] ERROR: " << exc.what() << endl;
        return 1;
    }
}
