#pragma once

#include <array>
#include <cmath>
#include <cstddef>
#include <cstdint>

namespace cde2::sim {

inline constexpr uint32_t kSimCoreAbiVersion = 1;
inline constexpr size_t kCacheLineBytes = 64;
inline constexpr size_t kMaxGravitySources = 128;
inline constexpr double kStandardGravity = 9.80665;

/// Generational 64-bit entity handle. Never tied to dense SoA array indices.
/// Invalid handle is {0, 0} (index == 0 is allowed only with generation >= 1).
struct EntityId {
    uint32_t index = 0;
    uint32_t generation = 0;

    constexpr bool valid() const noexcept { return generation != 0; }
    /// Generation zero retires an exhausted index so an ancient handle can never alias a new entity.
    constexpr EntityId next_generation() const noexcept { return {index, generation + 1u}; }
    constexpr uint64_t raw() const noexcept {
        return (static_cast<uint64_t>(generation) << 32) | static_cast<uint64_t>(index);
    }
    static constexpr EntityId from_raw(uint64_t bits) noexcept {
        return EntityId{static_cast<uint32_t>(bits & 0xFFFFFFFFu), static_cast<uint32_t>(bits >> 32)};
    }
    constexpr bool operator==(const EntityId& o) const noexcept = default;
    constexpr bool operator<(const EntityId& o) const noexcept { return raw() < o.raw(); }
};

inline constexpr EntityId kInvalidEntity{0, 0};

struct Vec3d {
    double x = 0.0;
    double y = 0.0;
    double z = 0.0;

    constexpr Vec3d operator+(const Vec3d& o) const noexcept { return {x + o.x, y + o.y, z + o.z}; }
    constexpr Vec3d operator-(const Vec3d& o) const noexcept { return {x - o.x, y - o.y, z - o.z}; }
    constexpr Vec3d operator*(double s) const noexcept { return {x * s, y * s, z * s}; }
    constexpr double dot(const Vec3d& o) const noexcept { return x * o.x + y * o.y + z * o.z; }
    constexpr Vec3d cross(const Vec3d& o) const noexcept {
        return {y * o.z - z * o.y, z * o.x - x * o.z, x * o.y - y * o.x};
    }
    double norm_sq() const noexcept { return x * x + y * y + z * z; }
    double norm() const noexcept { return std::sqrt(norm_sq()); }
    bool is_finite() const noexcept { return std::isfinite(x) && std::isfinite(y) && std::isfinite(z); }
};

struct Quatd {
    double w = 1.0;
    double x = 0.0;
    double y = 0.0;
    double z = 0.0;
};

enum class SimError : int32_t {
    Ok = 0,
    InvalidArgument = 1,
    NotFound = 2,
    OutOfMemory = 3,
    OutOfRange = 4,
    NonFiniteState = 5,
    StepUnderflow = 6,
    IoError = 7,
    Unsupported = 8,
};

enum class IntegratorKind : uint32_t {
    Dopri54 = 0,   ///< Dormand-Prince 5(4) adaptive with 4th-order dense output (implemented in skeleton).
    Dop853 = 1,    ///< Hairer-Norsett-Wanner 8(5,3) adaptive with 7th-order dense output (Phase 2).
    Symplectic4 = 2, ///< Fast fixed-step Yoshida-4 for unguided debris/ballistic clouds (optional).
};

enum EntityFlags : uint32_t {
    kFlagNone = 0u,
    kFlagActive = 1u << 0,
    kFlagManeuverable = 1u << 1,
    kFlagCollidable = 1u << 2,
    kFlagTargetable = 1u << 3,
    kFlagRecordDense = 1u << 4,
};

struct SimConfig {
    uint32_t worker_threads = 0;       ///< 0 = auto hardware_concurrency(). Never hard-capped at 4.
    uint32_t chunk_size = 64;          ///< Dynamic work-stealing chunk size (entities per claim).
    uint32_t initial_capacity = 16384; ///< Pre-reserved entity capacity to avoid hot-loop reallocs.
    IntegratorKind integrator = IntegratorKind::Dopri54;
    double abs_tol = 1e-6;             ///< Position/velocity absolute tolerance (SI: m, m/s).
    double rel_tol = 1e-9;             ///< Relative tolerance per adaptive step.
    double min_dt_s = 1e-4;            ///< Minimum adaptive substep (seconds).
    double max_dt_s = 60.0;            ///< Maximum adaptive substep (seconds).
    uint32_t max_substeps_per_tick = 4096;
};

struct StepStats {
    uint64_t active_entities = 0;
    uint64_t total_substeps = 0;
    uint64_t rejected_substeps = 0;
    uint64_t force_evaluations = 0;
    uint64_t step_wall_ns = 0;
    uint64_t gravity_prep_ns = 0;
    uint64_t spatial_build_ns = 0;
    uint64_t command_apply_ns = 0;
};

} // namespace cde2::sim
