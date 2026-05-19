// Jolt Physics Library (https://github.com/jrouwe/JoltPhysics)
// SPDX-FileCopyrightText: 2021 Jorrit Rouwe
// SPDX-License-Identifier: MIT
//
// JoltConsumer — 接收 REBOUND 二进制流并驱动 Jolt 运动学刚体。
//
// 用法:
//   JoltConsumer.exe [--port 7777] [--time-scale 1.0]
//
// 协议: rebound.jolt.kinematic.binary.v1
//   帧类型:
//     0x4A4F4C42  create_bodies — 创建运动学刚体
//     0x4A4F4C53  snapshot      — 更新刚体位置
//     0x4A4F4C45  end           — 结束流

// ── Jolt 头文件 ────────────────────────────────────────────
#include <Jolt/Jolt.h>
#include <Jolt/RegisterTypes.h>
#include <Jolt/Core/Factory.h>
#include <Jolt/Core/TempAllocator.h>
#include <Jolt/Core/JobSystemThreadPool.h>
#include <Jolt/Physics/PhysicsSettings.h>
#include <Jolt/Physics/PhysicsSystem.h>
#include <Jolt/Physics/Collision/Shape/SphereShape.h>
#include <Jolt/Physics/Body/BodyCreationSettings.h>
#include <Jolt/Physics/Body/BodyActivationListener.h>

// ── 跨平台 socket ──────────────────────────────────────────
#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>
#pragma comment(lib, "ws2_32.lib")
using socklen_t = int;
#define SHUT_RDWR SD_BOTH
#else
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <unistd.h>
#include <netdb.h>
#define SOCKET int
#define INVALID_SOCKET (-1)
#define SOCKET_ERROR   (-1)
#define closesocket    close
#endif

#include <iostream>
#include <vector>
#include <cstring>
#include <string>
#include <cstdarg>

JPH_SUPPRESS_WARNINGS

using namespace JPH;
using namespace JPH::literals;
using namespace std;

// ── 二进制协议常量 ──────────────────────────────────────────
constexpr uint32_t MAGIC_CREATE_BODIES = 0x4A4F4C42;
constexpr uint32_t MAGIC_SNAPSHOT      = 0x4A4F4C53;
constexpr uint32_t MAGIC_END           = 0x4A4F4C45;

// 帧结构（单字节对齐）
#pragma pack(push, 1)
struct ParticleState {
    uint32_t body_index;
    float    x, y, z;
    float    vx, vy, vz;
};
static_assert(sizeof(ParticleState) == 28, "ParticleState must be 28 bytes");

struct EndHeader {
    uint32_t magic;
    double   time;
};
static_assert(sizeof(EndHeader) == 12, "EndHeader must be 12 bytes");
#pragma pack(pop)

// ── 碰撞层 & 过滤器 ────────────────────────────────────────
namespace Layers {
    static constexpr ObjectLayer NON_MOVING = 0;
    static constexpr ObjectLayer MOVING     = 1;
    static constexpr ObjectLayer NUM_LAYERS = 2;
}

namespace BroadPhaseLayers {
    static constexpr BroadPhaseLayer NON_MOVING(0);
    static constexpr BroadPhaseLayer MOVING(1);
    static constexpr uint            NUM_LAYERS(2);
}

class ObjectLayerPairFilterImpl : public ObjectLayerPairFilter
{
public:
    virtual bool ShouldCollide(ObjectLayer inObj1, ObjectLayer inObj2) const override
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
    virtual uint GetNumBroadPhaseLayers() const override { return BroadPhaseLayers::NUM_LAYERS; }
    virtual BroadPhaseLayer GetBroadPhaseLayer(ObjectLayer inLayer) const override
    {
        return mMapping[inLayer];
    }
    virtual const char *GetBroadPhaseLayerName(BroadPhaseLayer inLayer) const override
    {
        switch ((BroadPhaseLayer::Type)inLayer)
        {
        case (BroadPhaseLayer::Type)BroadPhaseLayers::NON_MOVING:  return "NON_MOVING";
        case (BroadPhaseLayer::Type)BroadPhaseLayers::MOVING:      return "MOVING";
        default:                                                    return "INVALID";
        }
    }
private:
    BroadPhaseLayer mMapping[Layers::NUM_LAYERS];
};

class ObjectVsBroadPhaseLayerFilterImpl : public ObjectVsBroadPhaseLayerFilter
{
public:
    virtual bool ShouldCollide(ObjectLayer inLayer, BroadPhaseLayer inBP) const override
    {
        switch (inLayer)
        {
        case Layers::NON_MOVING: return inBP == BroadPhaseLayers::MOVING;
        case Layers::MOVING:     return true;
        default:                 return false;
        }
    }
};

// ── 日志回调 ───────────────────────────────────────────────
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
static bool AssertFailedImpl(const char *inExpr, const char *inMsg,
                              const char *inFile, uint inLine)
{
    cout << inFile << ":" << inLine << ": (" << inExpr << ") "
         << (inMsg ? inMsg : "") << endl;
    return true;
}
#endif

// ── 工具函数 ───────────────────────────────────────────────

/// 从 socket 精确读取 n 字节，失败返回 false
static bool ReadAll(SOCKET sock, char *buf, size_t n)
{
    size_t received = 0;
    while (received < n)
    {
        int r = recv(sock, buf + received, (int)(n - received), 0);
        if (r <= 0) return false;
        received += (size_t)r;
    }
    return true;
}

// ── 入口点 ─────────────────────────────────────────────────

int main(int argc, char **argv)
{
    // ── 解析命令行 ─────────────────────────────────────
    uint16_t port       = 7777;
    float    time_scale = 1.0f;

    for (int i = 1; i < argc; ++i)
    {
        if (strcmp(argv[i], "--port") == 0 && i + 1 < argc)
            port = (uint16_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--time-scale") == 0 && i + 1 < argc)
            time_scale = (float)atof(argv[++i]);
    }

    // ── Winsock 初始化 ─────────────────────────────────
#ifdef _WIN32
    WSADATA wsa;
    if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0)
    {
        cerr << "WSAStartup failed" << endl;
        return 1;
    }
#endif

    // ── 创建 TCP 监听 socket ───────────────────────────
    SOCKET server_sock = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (server_sock == INVALID_SOCKET)
    {
        cerr << "Failed to create socket" << endl;
        return 1;
    }

    // 允许端口重用
    int opt = 1;
    setsockopt(server_sock, SOL_SOCKET, SO_REUSEADDR,
                (const char *)&opt, sizeof(opt));

    sockaddr_in addr = {};
    addr.sin_family      = AF_INET;
    addr.sin_addr.s_addr = INADDR_ANY;
    addr.sin_port        = htons(port);

    if (::bind(server_sock, (sockaddr *)&addr, sizeof(addr)) == SOCKET_ERROR)
    {
        cerr << "Bind failed on port " << port << endl;
        closesocket(server_sock);
        return 1;
    }

    if (listen(server_sock, 1) == SOCKET_ERROR)
    {
        cerr << "Listen failed" << endl;
        closesocket(server_sock);
        return 1;
    }

    cout << "[JoltConsumer] Waiting for stream on port " << port
         << " ..." << endl;

    sockaddr_in client_addr = {};
    socklen_t   client_len  = sizeof(client_addr);
    SOCKET client_sock = accept(server_sock, (sockaddr *)&client_addr,
                                 &client_len);
    if (client_sock == INVALID_SOCKET)
    {
        cerr << "Accept failed" << endl;
        closesocket(server_sock);
        return 1;
    }
    cout << "[JoltConsumer] Client connected." << endl;

    // ── Jolt 初始化 ───────────────────────────────────
    RegisterDefaultAllocator();
    Trace = TraceImpl;
    JPH_IF_ENABLE_ASSERTS(AssertFailed = AssertFailedImpl;)

    Factory::sInstance = new Factory();
    RegisterTypes();

    TempAllocatorImpl temp_allocator(10 * 1024 * 1024);
    JobSystemThreadPool job_system(cMaxPhysicsJobs, cMaxPhysicsBarriers,
                                    max(1u, thread::hardware_concurrency() - 1));

    const uint cMaxBodies            = 65536;
    const uint cNumBodyMutexes       = 0;
    const uint cMaxBodyPairs         = 65536;
    const uint cMaxContactConstraints = 10240;

    BPLayerInterfaceImpl               bp_layer;
    ObjectVsBroadPhaseLayerFilterImpl  obj_vs_bp;
    ObjectLayerPairFilterImpl          obj_vs_obj;

    PhysicsSystem physics_system;
    physics_system.Init(cMaxBodies, cNumBodyMutexes, cMaxBodyPairs,
                         cMaxContactConstraints, bp_layer, obj_vs_bp, obj_vs_obj);

    BodyInterface &body_interface = physics_system.GetBodyInterface();

    // ── 主循环：读取并分发二进制帧 ─────────────────────
    vector<BodyID> body_ids;       // 按创建顺序储存刚体 ID
    double         prev_time = 0.0;
    bool           first_snapshot = true;
    uint32_t       snapshot_count = 0;

    bool running = true;
    while (running)
    {
        // 读取 magic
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
                cerr << "Failed to read create_bodies n_bodies" << endl;
                running = false;
                break;
            }

            cout << "[JoltConsumer] Creating " << n_bodies
                 << " kinematic bodies..." << endl;

            body_ids.reserve(n_bodies);

            for (uint32_t i = 0; i < n_bodies; ++i)
            {
                // 读取 name_len (u16)
                uint16_t name_len = 0;
                if (!ReadAll(client_sock, (char *)&name_len, sizeof(name_len)))
                {
                    cerr << "Failed to read body name_len" << endl;
                    running = false;
                    break;
                }

                // 读取 radius + mass (8 bytes)
                float radius = 0.0f, mass = 0.0f;
                if (!ReadAll(client_sock, (char *)&radius, sizeof(radius))
                    || !ReadAll(client_sock, (char *)&mass, sizeof(mass)))
                {
                    cerr << "Failed to read body radius/mass" << endl;
                    running = false;
                    break;
                }

                // 读取名称
                string name;
                if (name_len > 0)
                {
                    name.resize(name_len);
                    if (!ReadAll(client_sock, name.data(), name_len))
                    {
                        cerr << "Failed to read body name" << endl;
                        running = false;
                        break;
                    }
                }

                BodyCreationSettings settings(
                    new SphereShape(radius),
                    RVec3::sZero(),
                    Quat::sIdentity(),
                    EMotionType::Kinematic,
                    Layers::MOVING
                );
                settings.mUserData = i;
                settings.mOverrideMassProperties = EOverrideMassProperties::CalculateInertia;
                settings.mMassPropertiesOverride.mMass = (mass > 0.0f) ? mass : 1e-6f;

                BodyID id = body_interface.CreateAndAddBody(settings,
                                                             EActivation::Activate);
                body_ids.push_back(id);
            }
            break;
        }

        case MAGIC_SNAPSHOT:
        {
            double   snap_time = 0.0;
            uint32_t n_bodies  = 0;
            if (!ReadAll(client_sock, (char *)&snap_time, sizeof(snap_time))
                || !ReadAll(client_sock, (char *)&n_bodies, sizeof(n_bodies)))
            {
                cerr << "Failed to read snapshot header" << endl;
                running = false;
                break;
            }

            // 第一次 snapshot 用固定 dt_out 估值（后续用实际时间差）
            double dt = first_snapshot
                            ? (1.0 / 60.0)
                            : (snap_time - prev_time) * (double)time_scale;
            prev_time      = snap_time;
            first_snapshot = false;

            for (uint32_t i = 0; i < n_bodies; ++i)
            {
                ParticleState ps;
                if (!ReadAll(client_sock, (char *)&ps, sizeof(ps)))
                {
                    cerr << "Failed to read particle state" << endl;
                    running = false;
                    break;
                }

                if (ps.body_index < (uint32_t)body_ids.size())
                    body_interface.MoveKinematic(
                        body_ids[ps.body_index],
                        RVec3(ps.x, ps.y, ps.z),
                        Quat::sIdentity(),
                        (float)dt);
            }

            // 推进物理系统（维护 broad phase / 碰撞检测）
            physics_system.Update((float)dt, 1, &temp_allocator, &job_system);

            ++snapshot_count;
            if (snapshot_count % 60 == 0)
                cout << "[JoltConsumer] t=" << snap_time
                     << "  (" << snapshot_count << " snapshots)" << endl;
            break;
        }

        case MAGIC_END:
        {
            double end_time = 0.0;
            if (ReadAll(client_sock, (char *)&end_time, sizeof(end_time)))
                cout << "[JoltConsumer] End frame received at t="
                     << end_time << endl;
            else
                cout << "[JoltConsumer] End frame received (partial)."
                     << endl;
            running = false;
            break;
        }

        default:
            cerr << "[JoltConsumer] Unknown magic: 0x" << hex << magic
                 << dec << endl;
            running = false;
            break;
        }
    }

    // ── 清理 ──────────────────────────────────────────
    cout << "[JoltConsumer] Shutting down..." << endl;

    for (const auto &id : body_ids)
    {
        body_interface.RemoveBody(id);
        body_interface.DestroyBody(id);
    }

    UnregisterTypes();
    delete Factory::sInstance;
    Factory::sInstance = nullptr;

    shutdown(client_sock, SHUT_RDWR);
    closesocket(client_sock);
    closesocket(server_sock);
#ifdef _WIN32
    WSACleanup();
#endif

    cout << "[JoltConsumer] Done." << endl;
    return 0;
}
