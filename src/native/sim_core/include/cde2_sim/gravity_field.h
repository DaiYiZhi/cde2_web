#pragma once

#include <cstddef>
#include <cstdint>
#include <memory>
#include <span>
#include <string>
#include <vector>

#include "cde2_sim/types.h"

namespace cde2::sim {

/// Thread-local / stack-local SoA view of massive gravitational sources at one instant `t`.
/// Tiny fixed-capacity struct (~5 KB) that sits entirely inside L1 cache during force evals.
struct alignas(kCacheLineBytes) GravitySourcesSoA {
    uint32_t count = 0;
    double softening_sq = 0.0;
    alignas(kCacheLineBytes) double x[kMaxGravitySources]{};
    alignas(kCacheLineBytes) double y[kMaxGravitySources]{};
    alignas(kCacheLineBytes) double z[kMaxGravitySources]{};
    alignas(kCacheLineBytes) double vx[kMaxGravitySources]{};
    alignas(kCacheLineBytes) double vy[kMaxGravitySources]{};
    alignas(kCacheLineBytes) double vz[kMaxGravitySources]{};
    alignas(kCacheLineBytes) double mu[kMaxGravitySources]{};       ///< G * mass_kg (SI: m^3/s^2)
    alignas(kCacheLineBytes) double radius_m[kMaxGravitySources]{}; ///< Physical planetary surface radius
    uint32_t body_index[kMaxGravitySources]{};
};

/// Immutable, process-shareable, RAII memory-mapped CDE2TRK1 / CDE2TRK2 ephemeris rail.
///
/// Architectural invariant:
/// ZERO mutable state inside RailAsset! Multiple threads, worlds, and concurrent
/// maneuver preview workers share ONE `std::shared_ptr<const RailAsset>` with zero
/// duplicate mmaps and zero locks.
class RailAsset {
public:
    struct SourceMeta {
        uint32_t rail_body_index = 0;
        double mu_m3_s2 = 0.0;      ///< G * mass in SI (m^3 / s^2)
        double radius_m = 0.0;
        std::string body_id;
    };

    ~RailAsset();
    RailAsset(const RailAsset&) = delete;
    RailAsset& operator=(const RailAsset&) = delete;

    /// Open and mmap a CDE2TRK1 (linear) or CDE2TRK2 (Hermite) rail file read-only.
    /// A zero scale selects the file's units. A legacy file without units needs an explicit scale.
    /// Source strengths are already SI gravitational parameters (G times mass).
    static std::shared_ptr<const RailAsset> open(
        const std::string& path,
        double meters_per_unit,
        double g_si,
        std::vector<SourceMeta> sources,
        double softening_m,
        std::string* error_out = nullptr);

    bool is_hermite() const noexcept { return hermite_; }
    double t_start() const noexcept { return t_start_; }
    double t_end() const noexcept { return t_end_; }
    size_t frame_count() const noexcept { return frames_; }
    size_t body_count() const noexcept { return bodies_; }
    const std::vector<SourceMeta>& sources() const noexcept { return sources_; }

    /// Lock-free, strictly read-only evaluation of ONLY the configured gravity sources at `t`.
    bool sample_sources(double t, GravitySourcesSoA& out) const noexcept;

    /// Lock-free evaluation of a single rail body (e.g., for RTN/VNB reference frames).
    bool sample_body(double t, uint32_t rail_body_index, Vec3d& pos_m, Vec3d& vel_m_s) const noexcept;

private:
    RailAsset() = default;

    void* mapping_ = nullptr;
    size_t mapped_bytes_ = 0;
    size_t data_offset_ = 0;
    size_t frames_ = 0;
    size_t bodies_ = 0;
    double dt_ = 0.0;
    double t_start_ = 0.0;
    double t_end_ = 0.0;
    double meters_per_unit_ = 1.0;
    double softening_sq_ = 0.0;
    bool hermite_ = false;
    std::vector<SourceMeta> sources_;
};

/// Abstract read-only gravity field evaluated concurrently by all worker threads.
/// Implementations:
/// 1. StaticAnalyticGravityField: fixed/Keplerian/table sources for tests & benchmarks.
/// 2. RailGravityField: wraps an immutable `shared_ptr<const RailAsset>`.
/// 3. DynamicMassiveGravityField: one immutable window of external massive-body states.
class GravityField {
public:
    virtual ~GravityField() = default;
    virtual bool covers(double start, double end) const noexcept {
        return std::isfinite(start) && std::isfinite(end) && start <= end;
    }
    virtual bool sample_sources(double t, GravitySourcesSoA& out) const noexcept = 0;
    virtual bool sample_body(double t, uint32_t body_index, Vec3d& pos_m, Vec3d& vel_m_s) const noexcept = 0;
    virtual uint32_t source_count() const noexcept = 0;
};

/// Simple analytic / circular-or-static multi-body gravity field for unit tests and benchmarks.
class AnalyticGravityField final : public GravityField {
public:
    struct Body {
        Vec3d pos_m{};
        Vec3d vel_m_s{};
        double mu_m3_s2 = 0.0;
        double radius_m = 0.0;
        // Optional simple circular orbit around origin for moving-source tests:
        double orbit_radius_m = 0.0;
        double angular_rate_rad_s = 0.0;
        double initial_phase_rad = 0.0;
    };

    explicit AnalyticGravityField(std::vector<Body> bodies, double softening_m = 0.0);

    bool sample_sources(double t, GravitySourcesSoA& out) const noexcept override;
    bool sample_body(double t, uint32_t body_index, Vec3d& pos_m, Vec3d& vel_m_s) const noexcept override;
    uint32_t source_count() const noexcept override { return static_cast<uint32_t>(bodies_.size()); }

private:
    std::vector<Body> bodies_;
    double softening_sq_ = 0.0;
};

class RailGravityField final : public GravityField {
public:
    explicit RailGravityField(std::shared_ptr<const RailAsset> asset) : asset_(std::move(asset)) {}
    bool covers(double start, double end) const noexcept override {
        return asset_ && GravityField::covers(start, end) &&
            (!asset_->is_hermite() || (start >= asset_->t_start() && end <= asset_->t_end()));
    }
    bool sample_sources(double t, GravitySourcesSoA& out) const noexcept override {
        return asset_ && asset_->sample_sources(t, out);
    }
    bool sample_body(double t, uint32_t body_index, Vec3d& pos_m, Vec3d& vel_m_s) const noexcept override {
        return asset_ && asset_->sample_body(t, body_index, pos_m, vel_m_s);
    }
    uint32_t source_count() const noexcept override {
        return asset_ ? static_cast<uint32_t>(asset_->sources().size()) : 0u;
    }

private:
    std::shared_ptr<const RailAsset> asset_;
};

/// External IAS15 endpoint states, in SI. Body indices follow the order supplied at construction.
class DynamicMassiveGravityField final : public GravityField {
public:
    struct State { Vec3d position_m, velocity_m_s, acceleration_m_s2; };
    struct Body { State start, end; double mu_m3_s2, radius_m; };

    DynamicMassiveGravityField(double t0, double t1, std::span<const Body> bodies, double softening_m = 0);
    bool covers(double start, double end) const noexcept override;
    bool sample_sources(double t, GravitySourcesSoA& out) const noexcept override;
    bool sample_body(double t, uint32_t index, Vec3d& position, Vec3d& velocity) const noexcept override;
    uint32_t source_count() const noexcept override { return count_; }

private:
    using Lane = std::array<double, kMaxGravitySources>;
    struct Axis {
        std::array<Lane, 6> c;
        Lane end_position, start_velocity, end_velocity;
        void fit(size_t i, double h, double p0, double v0, double a0, double p1, double v1, double a1);
        bool sample(size_t i, double u, double h, double& position, double& velocity) const noexcept;
    };
    std::array<Axis, 3> axes_{};
    Lane mu_{}, radius_{};
    uint32_t count_;
    double t0_, t1_, h_, softening_sq_;
};

/// Vectorized Newtonian gravity acceleration over `count` entities in SoA form.
/// Computes exact FP64 sum without -ffast-math; inner loop designed for AVX2 auto-vectorization.
void compute_gravity_soa(
    const GravitySourcesSoA& sources,
    const double* __restrict x,
    const double* __restrict y,
    const double* __restrict z,
    double* __restrict gx,
    double* __restrict gy,
    double* __restrict gz,
    size_t count) noexcept;

} // namespace cde2::sim
