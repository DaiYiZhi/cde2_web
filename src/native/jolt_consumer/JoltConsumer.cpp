// JoltConsumer
//
// Modes:
//   1. Stream mode, compatible with the cde2.streams.binary producer.
//   2. Rail mode, reads CDE2TRK1 trajectory rails directly and drives Jolt at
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
#include <cstring>
#include <fstream>
#include <filesystem>
#include <iomanip>
#include <iostream>
#include <limits>
#include <memory>
#include <mutex>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>
#include "rail_metadata.h"

JPH_SUPPRESS_WARNINGS

using namespace JPH;
using namespace std;

constexpr uint32_t MAGIC_CREATE_BODIES = 0x4A4F4C42;
constexpr uint32_t MAGIC_SNAPSHOT      = 0x4A4F4C53;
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

struct RailState
{
    double x, y, z;
    double vx, vy, vz;
};
static_assert(sizeof(RailState) == 48, "RailState must be 48 bytes");
#pragma pack(pop)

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

class CollisionEventListener final : public ContactListener
{
public:
    void OnContactAdded(
        const Body &inBody1,
        const Body &inBody2,
        const ContactManifold &,
        ContactSettings &) override
    {
        uint64_t source_a = static_cast<uint64_t>(inBody1.GetUserData());
        uint64_t source_b = static_cast<uint64_t>(inBody2.GetUserData());
        if (source_b < source_a)
            swap(source_a, source_b);

        // Jolt invokes contact callbacks from worker threads.  Keep stdout on
        // the main thread and only enqueue the immutable source-index pair
        // here; PhysicsSystem::Update joins all jobs before Drain returns.
        lock_guard<mutex> lock(mMutex);
        mPendingBegins.emplace_back(source_a, source_b);
    }

    vector<pair<uint64_t, uint64_t>> DrainBegins()
    {
        vector<pair<uint64_t, uint64_t>> events;
        {
            lock_guard<mutex> lock(mMutex);
            events.swap(mPendingBegins);
        }
        sort(events.begin(), events.end());
        events.erase(unique(events.begin(), events.end()), events.end());
        return events;
    }

private:
    mutex mMutex;
    vector<pair<uint64_t, uint64_t>> mPendingBegins;
};

static void EmitCollisionBeginEvents(CollisionEventListener &listener, double simulation_time_s, uint64_t step)
{
    for (const auto &[source_a, source_b] : listener.DrainBegins())
    {
        ostringstream event;
        event << "{\"schema\":\"cde2.jolt.collision_begin.v1\","
              << "\"type\":\"collision_begin\","
              << "\"body_a\":{\"user_data\":" << source_a << ",\"source_index\":" << source_a << "},"
              << "\"body_b\":{\"user_data\":" << source_b << ",\"source_index\":" << source_b << "},"
              << "\"simulation_time_s\":";
        if (std::isfinite(simulation_time_s))
            event << setprecision(17) << simulation_time_s;
        else
            event << "null";
        event << ",\"step\":" << step << '}';
        cout << event.str() << endl;
    }
}

static void TraceImpl(const char *inFMT, ...)
{
    va_list list;
    va_start(list, inFMT);
    char buf[1024];
    vsnprintf(buf, sizeof(buf), inFMT, list);
    va_end(list);
    cout << buf << endl;
}

#ifdef JPH_ENABLE_ASSERTS
static bool AssertFailedImpl(const char *inExpr, const char *inMsg, const char *inFile, uint inLine)
{
    cout << inFile << ":" << inLine << ": (" << inExpr << ") " << (inMsg ? inMsg : "") << endl;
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
    float radius_scale = 1.0f;
    string origin_body;
    uint threads = max(1u, thread::hardware_concurrency() > 1 ? thread::hardware_concurrency() - 1 : 1u);
    uint collision_steps = 1;
    bool realtime = true;
};

struct BodyDesc
{
    string id;
    string display_name;
    float radius = 1.0f;
    float mass = 1.0f;
};

static string ToLower(string value)
{
    transform(value.begin(), value.end(), value.begin(), [](unsigned char c) { return (char)tolower(c); });
    return value;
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
            for(const auto& obj:meta.json.at("bodies").array) {
                BodyDesc body;body.id=obj.at("body_id").string();
                body.display_name=obj.object.count("display_name")?obj.at("display_name").string():body.id;
                body.radius=obj.object.count("radius")?float(obj.at("radius").numeric()):1.f;
                body.mass=obj.object.count("mass_kg")?float(obj.at("mass_kg").numeric()):1.f;
                mBodies.push_back(body);
            }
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
            body.radius = (float)JsonNumber(obj, "radius", 1.0);
            body.mass = (float)JsonNumber(obj, "mass_kg", 1.0);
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
            auto a=ReadFrame(uint32_t(q.left)), b=ReadFrame(uint32_t(q.left+1));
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
        vector<RailState> a = ReadFrame(left);
        vector<RailState> b = ReadFrame(left + 1);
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
    vector<RailState> ReadFrame(uint32_t frame_index)
    {
        vector<RailState> states(mBodyCount);
        uint64_t offset = mDataOffset + (uint64_t)frame_index * (uint64_t)mBodyCount * sizeof(RailState);
        mFile.seekg((streamoff)offset, ios::beg);
        mFile.read(reinterpret_cast<char *>(states.data()), (streamsize)(states.size() * sizeof(RailState)));
        if (!mFile)
            throw runtime_error("Failed to read rail frame");
        return states;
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
    JoltFoundation()
    {
        RegisterDefaultAllocator();
        Trace = TraceImpl;
        JPH_IF_ENABLE_ASSERTS(AssertFailed = AssertFailedImpl;)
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
        : temp_allocator(32 * 1024 * 1024),
          job_system(cMaxPhysicsJobs, cMaxPhysicsBarriers, max(1u, threads))
    {
        physics.Init(65536, 0, 65536, 10240, bp_layer, obj_vs_bp, obj_vs_obj);
        physics.SetContactListener(&contact_listener);
    }

    TempAllocatorImpl temp_allocator;
    JobSystemThreadPool job_system;
    BPLayerInterfaceImpl bp_layer;
    ObjectVsBroadPhaseLayerFilterImpl obj_vs_bp;
    ObjectLayerPairFilterImpl obj_vs_obj;
    CollisionEventListener contact_listener;
    PhysicsSystem physics;
};

// The local game supplies both endpoints relative to the other body's center
// in SI meters. Jolt decides contact even when both endpoints are separated.
static int RunEncounterQueries()
{
    JoltFoundation foundation;
    cout << "CDE2-JOLT-CAST-1" << endl;
    float a, b, sx, sy, sz, ex, ey, ez;
    while (cin >> a >> b >> sx >> sy >> sz >> ex >> ey >> ez)
    {
        if (!(a > 0 && b > 0) || !isfinite(a) || !isfinite(b) || !isfinite(sx) ||
            !isfinite(sy) || !isfinite(sz) || !isfinite(ex) || !isfinite(ey) || !isfinite(ez))
            throw runtime_error("Invalid encounter sphere");
        SphereShape moving(a), other(b);
        Vec3 start(sx, sy, sz), end(ex, ey, ez);
        auto overlaps = [&](Vec3Arg offset) {
            AnyHitCollisionCollector<CollideShapeCollector> hit;
            CollisionDispatch::sCollideShapeVsShape(&moving, &other, Vec3::sOne(), Vec3::sOne(),
                Mat44::sTranslation(offset), Mat44::sIdentity(), {}, {}, {}, hit);
            return hit.HadHit();
        };
        bool at_end = overlaps(end);
        float fraction = -1;
        if (overlaps(start))
            fraction = 0;
        else if ((end - start).LengthSq() > 0)
        {
            ShapeCast cast(&moving, Vec3::sOne(), Mat44::sTranslation(start), end - start);
            ClosestHitCollisionCollector<CastShapeCollector> hit;
            CollisionDispatch::sCastShapeVsShapeLocalSpace(cast, {}, &other, Vec3::sOne(),
                ShapeFilter(), Mat44::sIdentity(), {}, {}, hit);
            if (hit.HadHit())
                fraction = hit.mHit.mFraction;
        }
        if (fraction < 0 && at_end)
            fraction = 1;
        cout << setprecision(9) << fraction << ' ' << at_end << endl;
    }
    return cin.eof() ? 0 : 1;
}

static vector<BodyID> CreateKinematicBodies(PhysicsRuntime &runtime, const vector<BodyDesc> &bodies, float radius_scale)
{
    vector<BodyID> ids;
    ids.reserve(bodies.size());
    BodyInterface &body_interface = runtime.physics.GetBodyInterface();

    for (size_t i = 0; i < bodies.size(); ++i)
    {
        float radius = max(0.001f, bodies[i].radius * radius_scale);
        BodyCreationSettings settings(new SphereShape(radius), RVec3::sZero(), Quat::sIdentity(), EMotionType::Kinematic, Layers::MOVING);
        settings.mUserData = (uint64_t)i;
        settings.mCollideKinematicVsNonDynamic = true;
        ids.push_back(body_interface.CreateAndAddBody(settings, EActivation::Activate));
        cout << "[JoltConsumer] body " << i << ": " << bodies[i].display_name << " radius=" << radius << " source_mass=" << bodies[i].mass << endl;
    }
    return ids;
}

static void DestroyBodies(PhysicsRuntime &runtime, const vector<BodyID> &ids)
{
    BodyInterface &body_interface = runtime.physics.GetBodyInterface();
    for (BodyID id : ids)
    {
        body_interface.RemoveBody(id);
        body_interface.DestroyBody(id);
    }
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

static RVec3 ToJoltPosition(const RailState &state, const RailState *origin, double scale)
{
    double ox = origin ? origin->x : 0.0;
    double oy = origin ? origin->y : 0.0;
    double oz = origin ? origin->z : 0.0;
    return RVec3(
        static_cast<float>((state.x - ox) * scale),
        static_cast<float>((state.y - oy) * scale),
        static_cast<float>((state.z - oz) * scale));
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
    JoltFoundation foundation;
    PhysicsRuntime runtime(options.threads);
    RailEphemerisProvider rails(options.rails_path);
    rails.RequireCoverage(0,options.duration_seconds>=0?options.duration_seconds:rails.Duration());

    vector<BodyID> ids = CreateKinematicBodies(runtime, rails.Bodies(), options.radius_scale);
    int origin_index = FindBodyIndex(rails.Bodies(), options.origin_body);
    double duration = options.duration_seconds >= 0.0 ? min(options.duration_seconds, rails.Duration()) : rails.Duration();

    cout << "[JoltConsumer] Rail mode"
         << " bodies=" << rails.Bodies().size()
         << " duration=" << duration
         << " physics_dt=" << options.physics_dt
         << " time_scale=" << options.time_scale
         << " threads=" << options.threads
         << " collision_steps=" << options.collision_steps
         << " origin=" << (origin_index >= 0 ? rails.Bodies()[(size_t)origin_index].display_name : string("none"))
         << endl;

    BodyInterface &body_interface = runtime.physics.GetBodyInterface();
    RuntimeTiming timing(options.time_scale, options.physics_dt);
    StartControlThread(options.control_port, timing);
    auto wall_start = chrono::steady_clock::now();
    double sim_time = 0.0;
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
        vector<RailState> states = rails.Sample(sim_time);
        const RailState *origin = origin_index >= 0 ? &states[(size_t)origin_index] : nullptr;
        for (size_t i = 0; i < states.size() && i < ids.size(); ++i)
        {
            RVec3 position = ToJoltPosition(states[i], origin, options.position_scale);
            if (step_count == 0)
                body_interface.SetPositionAndRotation(ids[i], position, Quat::sIdentity(), EActivation::Activate);
            else
                body_interface.MoveKinematic(ids[i], position, Quat::sIdentity(), (float)options.physics_dt);
        }

        auto physics_begin = timing_log.is_open() ? chrono::steady_clock::now() : chrono::steady_clock::time_point{};
        runtime.physics.Update((float)options.physics_dt, options.collision_steps, &runtime.temp_allocator, &runtime.job_system);
        auto physics_end = timing_log.is_open() ? chrono::steady_clock::now() : chrono::steady_clock::time_point{};

        ++step_count;
        EmitCollisionBeginEvents(runtime.contact_listener, sim_time, step_count);
        if (timing_log.is_open())
        {
            auto step_end = chrono::steady_clock::now();
            timing_log << step_count << ',' << sim_time << ','
                       << chrono::duration<double>(step_begin.time_since_epoch()).count() << ','
                       << chrono::duration<double>(step_end.time_since_epoch()).count() << ','
                       << chrono::duration<double, milli>(physics_end - physics_begin).count() << ','
                       << chrono::duration<double, milli>(step_end - step_begin).count() << '\n';
            if (step_count % 600 == 0)
                timing_log.flush();
        }
        if (step_count % 600 == 0)
            cout << "[JoltConsumer] sim_time=" << sim_time << " steps=" << step_count << endl;

        sim_time += options.physics_dt * scale;
        if (options.realtime)
        {
            ++pacing_step_count;
            auto desired = chrono::duration<double>(pacing_step_count * options.physics_dt);
            auto elapsed = chrono::duration<double>(chrono::steady_clock::now() - wall_start);
            if (elapsed < desired)
                this_thread::sleep_for(desired - elapsed);
        }
    }

    DestroyBodies(runtime, ids);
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

static int RunStreamMode(const Options &options)
{
    SOCKET client_sock = AcceptClient(options.port);

    JoltFoundation foundation;
    PhysicsRuntime runtime(options.threads);
    vector<BodyID> body_ids;
    BodyInterface &body_interface = runtime.physics.GetBodyInterface();

    double prev_time = 0.0;
    bool first_snapshot = true;
    uint32_t snapshot_count = 0;
    bool running = true;
    RuntimeTiming timing(options.time_scale, options.physics_dt);
    StartControlThread(options.control_port, timing);

    while (running)
    {
        uint32_t magic = 0;
        if (!ReadAll(client_sock, (char *)&magic, sizeof(magic)))
            break;

        switch (magic)
        {
        case MAGIC_CREATE_BODIES:
        {
            uint32_t n_bodies = 0;
            if (!ReadAll(client_sock, (char *)&n_bodies, sizeof(n_bodies)))
            {
                running = false;
                break;
            }
            cout << "[JoltConsumer] Creating " << n_bodies << " streamed kinematic bodies..." << endl;
            body_ids.reserve(n_bodies);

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

                BodyCreationSettings settings(new SphereShape(max(0.001f, radius)), RVec3::sZero(), Quat::sIdentity(), EMotionType::Kinematic, Layers::MOVING);
                settings.mUserData = (uint64_t)i;
                settings.mCollideKinematicVsNonDynamic = true;
                body_ids.push_back(body_interface.CreateAndAddBody(settings, EActivation::Activate));
                cout << "[JoltConsumer] body " << i << ": " << name << endl;
            }
            break;
        }

        case MAGIC_SNAPSHOT:
        {
            double snap_time = 0.0;
            uint32_t n_bodies = 0;
            if (!ReadAll(client_sock, (char *)&snap_time, sizeof(snap_time)) ||
                !ReadAll(client_sock, (char *)&n_bodies, sizeof(n_bodies)))
            {
                running = false;
                break;
            }

            while (timing.paused.load())
                this_thread::sleep_for(chrono::milliseconds(50));
            double bridge_scale = timing.time_scale.load();
            bool is_first_snapshot = first_snapshot;
            double dt = is_first_snapshot ? options.physics_dt : max(options.physics_dt, (snap_time - prev_time) * bridge_scale);
            prev_time = snap_time;
            first_snapshot = false;

            for (uint32_t i = 0; i < n_bodies; ++i)
            {
                ParticleState ps;
                if (!ReadAll(client_sock, (char *)&ps, sizeof(ps)))
                {
                    running = false;
                    break;
                }
                if (ps.body_index < (uint32_t)body_ids.size())
                {
                    RVec3 position(ps.x, ps.y, ps.z);
                    // Stream snapshots are authoritative external states.  A
                    // kinematic sweep reaches its target only after Update,
                    // which attributes a newly overlapping pair to the next
                    // snapshot.  Teleport before Update so ContactListener
                    // events carry the timestamp/sequence of the snapshot
                    // that actually introduced the overlap.
                    body_interface.SetPositionAndRotation(body_ids[ps.body_index], position, Quat::sIdentity(), EActivation::Activate);
                }
            }

            runtime.physics.Update((float)dt, options.collision_steps, &runtime.temp_allocator, &runtime.job_system);
            ++snapshot_count;
            EmitCollisionBeginEvents(runtime.contact_listener, snap_time, snapshot_count);
            if (snapshot_count % 60 == 0)
                cout << "[JoltConsumer] t=" << snap_time << " (" << snapshot_count << " snapshots)" << endl;
            break;
        }

        case MAGIC_END:
        {
            double end_time = 0.0;
            if (ReadAll(client_sock, (char *)&end_time, sizeof(end_time)))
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

    DestroyBodies(runtime, body_ids);
    shutdown(client_sock, SHUT_RDWR);
    closesocket(client_sock);
#ifdef _WIN32
    WSACleanup();
#endif
    cout << "[JoltConsumer] Stream mode done." << endl;
    return 0;
}

static void PrintUsage()
{
    cout << "Usage:\n"
         << "  JoltConsumer.exe --port 7777 --time-scale 1\n"
         << "  JoltConsumer.exe --rails data\\rails\\solar_system_de440.trk --physics-dt 0.0166667 --time-scale 3600 --position-scale 1e-11\n"
         << "\nOptions:\n"
         << "  --rails <path>          Run fixed-step rail mode from CDE2TRK1 cache.\n"
         << "  --timing-log <path>     New CSV file for rail step diagnostics; opt-in.\n"
         << "  --port <port>           Stream mode TCP port.\n"
         << "  --control-port <port>   Optional localhost runtime timing control port.\n"
         << "  --physics-dt <seconds>  Fixed Jolt timestep for rail mode.\n"
         << "  --time-scale <scale>    Rail seconds per wall/physics second.\n"
         << "  --duration <seconds>    Rail mode duration; default uses cache duration.\n"
         << "  --position-scale <s>    Scale rail positions into Jolt local units.\n"
         << "  --radius-scale <s>      Scale rail radii.\n"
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
        else if (arg == "--position-scale")
            options.position_scale = atof(need_value("--position-scale"));
        else if (arg == "--radius-scale")
            options.radius_scale = (float)atof(need_value("--radius-scale"));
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
