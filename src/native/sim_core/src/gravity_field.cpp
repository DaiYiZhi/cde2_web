#include "cde2_sim/gravity_field.h"

#include <algorithm>
#include <bit>
#include <cmath>
#include <cstring>
#include <limits>
#include <stdexcept>

#include "../../jolt_consumer/rail_metadata.h"

#if !defined(_WIN32)
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace cde2::sim {

namespace {
constexpr size_t kMaxRailHeader = 4 * 1024 * 1024;
constexpr size_t kRailRowBytes = 6 * sizeof(double);
static_assert(std::endian::native == std::endian::little && sizeof(double) == 8);

size_t legacy_dimension(const cde2_rail::Json& json, const char* key) {
    const auto& value = json.at(key);
    const double n = value.numeric();
    if (!value.integer || n < 1 || n > UINT32_MAX) throw std::invalid_argument("Invalid Rail dimension");
    return static_cast<size_t>(n);
}

double rail_scale(const cde2_rail::Json& json, double supplied) {
    if (!json.object.contains("units")) {
        if (supplied > 0) return supplied;
        throw std::invalid_argument("Legacy Rail without units needs meters_per_unit");
    }
    const auto& units = json.at("units");
    const auto& unit = units.at("position").string();
    const double scale = unit == "m" ? 1.0 : unit == "km" ? 1000.0 : unit == "cm" ? 0.01 : 0.0;
    if (scale == 0 || (supplied != 0 && supplied != scale) ||
        (units.object.contains("velocity") && units.at("velocity").string() != unit + "/s") ||
        (units.object.contains("time") && units.at("time").string() != "s"))
        throw std::invalid_argument("Inconsistent Rail units");
    return scale;
}
} // namespace

RailAsset::~RailAsset() {
#if !defined(_WIN32)
    if (mapping_) ::munmap(mapping_, mapped_bytes_);
#endif
}

std::shared_ptr<const RailAsset> RailAsset::open(
    const std::string& path, double meters_per_unit, double g_si, std::vector<SourceMeta> sources,
    double softening_m, std::string* error_out) {
    auto fail = [&](const char* message) -> std::shared_ptr<const RailAsset> {
        if (error_out) *error_out = message;
        return nullptr;
    };
#if defined(_WIN32)
    (void)path; (void)meters_per_unit; (void)g_si; (void)sources; (void)softening_m;
    return fail("RailAsset requires POSIX mmap");
#else
    if (!std::isfinite(meters_per_unit) || meters_per_unit < 0 || !std::isfinite(g_si) || g_si < 0 ||
        !std::isfinite(softening_m * softening_m) || softening_m < 0 || sources.size() > kMaxGravitySources)
        return fail("Invalid Rail parameters");

    std::shared_ptr<RailAsset> asset(new RailAsset());
    const int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
    if (fd < 0) return fail("Cannot open Rail file");
    struct stat st {};
    if (::fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size < 12 ||
        static_cast<uintmax_t>(st.st_size) > SIZE_MAX) {
        ::close(fd);
        return fail("Invalid Rail file size");
    }
    const size_t bytes = static_cast<size_t>(st.st_size);
    void* mapping = ::mmap(nullptr, bytes, PROT_READ, MAP_PRIVATE, fd, 0);
    ::close(fd);
    if (mapping == MAP_FAILED) return fail("Cannot map Rail file");
    asset->mapping_ = mapping;
    asset->mapped_bytes_ = bytes;
    const char* data = static_cast<const char*>(mapping);
    asset->hermite_ = std::memcmp(data, "CDE2TRK2", 8) == 0;
    if (!asset->hermite_ && std::memcmp(data, "CDE2TRK1", 8)) return fail("Invalid Rail magic");
    uint32_t header_len;
    std::memcpy(&header_len, data + 8, sizeof(header_len));
    if (!header_len || header_len > kMaxRailHeader || header_len > bytes - 12)
        return fail("Invalid Rail header length");
    asset->data_offset_ = 12 + header_len;

    try {
        const std::string header(data + 12, header_len);
        cde2_rail::Json json;
        if (asset->hermite_) {
            cde2_rail::Metadata meta(header);
            asset->frames_ = meta.frames;
            asset->bodies_ = meta.bodies;
            asset->dt_ = meta.dt;
            asset->t_start_ = meta.start;
            asset->t_end_ = meta.end;
            json = std::move(meta.json);
        } else {
            json = cde2_rail::JsonParser(header).parse();
            if ((json.object.contains("schema") && json.at("schema").string() != "cde2.trajectory_rails.v1") ||
                (json.object.contains("version") && json.at("version").numeric() != 1))
                return fail("Invalid legacy Rail schema");
            if (json.object.contains("interpolation")) {
                const auto& policy = json.at("interpolation");
                if (policy.kind != 'n' && policy.string() != "linear-v1" && policy.string() != "linear_or_hermite_runtime")
                    return fail("Invalid legacy Rail interpolation");
            }
            asset->frames_ = legacy_dimension(json, "frame_count");
            asset->bodies_ = legacy_dimension(json, "body_count");
            const auto& rows = json.at("bodies");
            if (rows.kind != 'a' || rows.array.size() != asset->bodies_) return fail("Rail body count mismatch");
            for (const auto& row : rows.array) {
                if (row.kind != 'o') return fail("Invalid legacy Rail body metadata");
            }
            asset->dt_ = json.at("sample_dt_seconds").numeric();
            const double last = (asset->frames_ - 1) * asset->dt_;
            asset->t_end_ = json.object.contains("duration_seconds") ? json.at("duration_seconds").numeric() : last;
            if (json.object.contains("t_end_seconds")) {
                const double end = json.at("t_end_seconds").numeric();
                if (json.object.contains("duration_seconds") && end != asset->t_end_) return fail("Rail duration mismatch");
                asset->t_end_ = end;
            }
            if (asset->frames_ < 2 || asset->dt_ <= 0 || !std::isfinite(last) ||
                (json.object.contains("t_start_seconds") && json.at("t_start_seconds").numeric() != 0) ||
                asset->t_end_ <= (asset->frames_ - 2) * asset->dt_ || asset->t_end_ > last)
                return fail("Invalid legacy Rail coverage");
        }
        asset->meters_per_unit_ = rail_scale(json, meters_per_unit);
        for (size_t i = 0; i < sources.size(); ++i) {
            const auto& source = sources[i];
            if (source.rail_body_index >= asset->bodies_ || source.rail_body_index > INT32_MAX ||
                !std::isfinite(source.mu_m3_s2) || source.mu_m3_s2 < 0 ||
                !std::isfinite(source.radius_m) || source.radius_m < 0)
                return fail("Invalid Rail gravity source");
            if (!source.body_id.empty() &&
                json.at("bodies").array[source.rail_body_index].at("body_id").string() != source.body_id)
                return fail("Rail body identity mismatch");
            for (size_t j = 0; j < i; ++j)
                if (sources[j].rail_body_index == source.rail_body_index) return fail("Duplicate Rail gravity source");
        }
    } catch (const std::invalid_argument& error) {
        return fail(error.what());
    }

    const size_t payload = bytes - asset->data_offset_;
    if (asset->frames_ > payload / kRailRowBytes / asset->bodies_ ||
        asset->frames_ * asset->bodies_ * kRailRowBytes != payload)
        return fail("Rail payload byte length mismatch");
    for (size_t offset = asset->data_offset_; offset < bytes; offset += sizeof(double)) {
        double value;
        std::memcpy(&value, data + offset, sizeof(value));
        if (!std::isfinite(value * asset->meters_per_unit_)) return fail("Non-finite Rail state in SI");
    }
    asset->softening_sq_ = softening_m * softening_m;
    asset->sources_ = std::move(sources);
    return asset;
#endif
}

bool RailAsset::sample_body(double t, uint32_t body, Vec3d& pos_m, Vec3d& vel_m_s) const noexcept {
    cde2_rail::Interval q;
    if (body >= bodies_ || !cde2_rail::interval(t, frames_, dt_, hermite_, t_start_, t_end_, q)) return false;
    const char* data = static_cast<const char*>(mapping_) + data_offset_;
    auto read = [&](size_t frame, double* row) {
        std::memcpy(row, data + (frame * bodies_ + body) * kRailRowBytes, kRailRowBytes);
    };
    double row[6];
    if (q.u == 0 || q.u == 1) {
        read(q.left + (q.u == 1), row);
    } else {
        double left[6], right[6];
        read(q.left, left);
        read(q.left + 1, right);
        if (!cde2_rail::evaluate(left, right, q, hermite_, row)) return false;
    }
    pos_m = Vec3d{row[0], row[1], row[2]} * meters_per_unit_;
    vel_m_s = Vec3d{row[3], row[4], row[5]} * meters_per_unit_;
    return pos_m.is_finite() && vel_m_s.is_finite();
}

bool RailAsset::sample_sources(double t, GravitySourcesSoA& out) const noexcept {
    if (!std::isfinite(t) || (hermite_ && (t < t_start_ || t > t_end_))) return false;
    out.count = static_cast<uint32_t>(sources_.size());
    out.softening_sq = softening_sq_;
    for (size_t i = 0; i < sources_.size(); ++i) {
        Vec3d p{}, v{};
        if (!sample_body(t, sources_[i].rail_body_index, p, v)) return false;
        out.x[i] = p.x;
        out.y[i] = p.y;
        out.z[i] = p.z;
        out.vx[i] = v.x;
        out.vy[i] = v.y;
        out.vz[i] = v.z;
        out.mu[i] = sources_[i].mu_m3_s2;
        out.radius_m[i] = sources_[i].radius_m;
        out.body_index[i] = sources_[i].rail_body_index;
    }
    return true;
}

void DynamicMassiveGravityField::Axis::fit(
    size_t i, double h, double p0, double v0, double a0, double p1, double v1, double a1) {
    c[0][i] = p0;
    c[1][i] = v0 * h;
    c[2][i] = 0.5 * a0 * h * h;
    const double dp = (p1 - p0) - c[1][i] - c[2][i];
    const double dv = v1 * h - c[1][i] - 2 * c[2][i];
    const double da = a1 * h * h - 2 * c[2][i];
    c[3][i] = 10 * dp - 4 * dv + 0.5 * da;
    c[4][i] = -15 * dp + 7 * dv - da;
    c[5][i] = 6 * dp - 3 * dv + 0.5 * da;
    for (const auto& term : c)
        if (!std::isfinite(term[i])) throw std::invalid_argument("Non-finite Hermite coefficient");
    end_position[i] = p1;
    start_velocity[i] = v0;
    end_velocity[i] = v1;
}

bool DynamicMassiveGravityField::Axis::sample(
    size_t i, double u, double h, double& p, double& v) const noexcept {
    if (u == 0 || u == 1) {
        p = u == 0 ? c[0][i] : end_position[i];
        v = u == 0 ? start_velocity[i] : end_velocity[i];
    } else {
        p = c[0][i] + u*(c[1][i] + u*(c[2][i] + u*(c[3][i] + u*(c[4][i] + u*c[5][i]))));
        v = (c[1][i] + u*(2*c[2][i] + u*(3*c[3][i] + u*(4*c[4][i] + u*5*c[5][i])))) / h;
    }
    return std::isfinite(p) && std::isfinite(v);
}

DynamicMassiveGravityField::DynamicMassiveGravityField(
    double t0, double t1, std::span<const Body> bodies, double softening_m)
    : count_(static_cast<uint32_t>(bodies.size())), t0_(t0), t1_(t1), h_(t1-t0),
      softening_sq_(softening_m * softening_m) {
    if (!std::isfinite(h_) || h_ <= 0 || !std::isfinite(softening_sq_) || softening_m < 0 ||
        bodies.size() > kMaxGravitySources)
        throw std::invalid_argument("Invalid massive-body window");
    for (size_t i = 0; i < bodies.size(); ++i) {
        const auto& [a, b, mu, radius] = bodies[i];
        if (!std::isfinite(mu) || mu < 0 || !std::isfinite(radius) || radius < 0)
            throw std::invalid_argument("Invalid massive-body parameters");
        mu_[i] = mu;
        radius_[i] = radius;
        axes_[0].fit(i, h_, a.position_m.x, a.velocity_m_s.x, a.acceleration_m_s2.x,
                            b.position_m.x, b.velocity_m_s.x, b.acceleration_m_s2.x);
        axes_[1].fit(i, h_, a.position_m.y, a.velocity_m_s.y, a.acceleration_m_s2.y,
                            b.position_m.y, b.velocity_m_s.y, b.acceleration_m_s2.y);
        axes_[2].fit(i, h_, a.position_m.z, a.velocity_m_s.z, a.acceleration_m_s2.z,
                            b.position_m.z, b.velocity_m_s.z, b.acceleration_m_s2.z);
    }
}

bool DynamicMassiveGravityField::covers(double start, double end) const noexcept {
    return t0_ <= start && start <= end && end <= t1_;
}

bool DynamicMassiveGravityField::sample_body(double t, uint32_t i, Vec3d& p, Vec3d& v) const noexcept {
    if (i >= count_ || !covers(t, t)) return false;
    const double u = (t - t0_) / h_;
    return axes_[0].sample(i, u, h_, p.x, v.x) && axes_[1].sample(i, u, h_, p.y, v.y) &&
           axes_[2].sample(i, u, h_, p.z, v.z);
}

bool DynamicMassiveGravityField::sample_sources(double t, GravitySourcesSoA& out) const noexcept {
    if (!covers(t, t)) return false;
    const double u = (t - t0_) / h_;
    out.count = count_;
    out.softening_sq = softening_sq_;
    for (uint32_t i = 0; i < count_; ++i) {
        if (!axes_[0].sample(i, u, h_, out.x[i], out.vx[i]) ||
            !axes_[1].sample(i, u, h_, out.y[i], out.vy[i]) ||
            !axes_[2].sample(i, u, h_, out.z[i], out.vz[i])) return false;
        out.mu[i] = mu_[i];
        out.radius_m[i] = radius_[i];
        out.body_index[i] = i;
    }
    return true;
}

AnalyticGravityField::AnalyticGravityField(std::vector<Body> bodies, double softening_m)
    : bodies_(std::move(bodies)), softening_sq_(softening_m * softening_m) {
    if (bodies_.size() > kMaxGravitySources) {
        bodies_.resize(kMaxGravitySources);
    }
}

bool AnalyticGravityField::sample_body(double t, uint32_t body_index, Vec3d& pos_m, Vec3d& vel_m_s) const noexcept {
    if (body_index >= bodies_.size() || !std::isfinite(t)) return false;
    const auto& b = bodies_[body_index];
    if (b.orbit_radius_m > 0.0 && b.angular_rate_rad_s != 0.0) {
        const double theta = b.initial_phase_rad + b.angular_rate_rad_s * t;
        const double ct = std::cos(theta);
        const double st = std::sin(theta);
        const double speed = b.orbit_radius_m * b.angular_rate_rad_s;
        pos_m = {b.pos_m.x + b.orbit_radius_m * ct, b.pos_m.y + b.orbit_radius_m * st, b.pos_m.z};
        vel_m_s = {b.vel_m_s.x - speed * st, b.vel_m_s.y + speed * ct, b.vel_m_s.z};
    } else {
        pos_m = {b.pos_m.x + b.vel_m_s.x * t, b.pos_m.y + b.vel_m_s.y * t, b.pos_m.z + b.vel_m_s.z * t};
        vel_m_s = b.vel_m_s;
    }
    return pos_m.is_finite() && vel_m_s.is_finite();
}

bool AnalyticGravityField::sample_sources(double t, GravitySourcesSoA& out) const noexcept {
    out.count = static_cast<uint32_t>(bodies_.size());
    out.softening_sq = softening_sq_;
    for (size_t i = 0; i < bodies_.size(); ++i) {
        Vec3d p{}, v{};
        if (!sample_body(t, static_cast<uint32_t>(i), p, v)) return false;
        out.x[i] = p.x;
        out.y[i] = p.y;
        out.z[i] = p.z;
        out.vx[i] = v.x;
        out.vy[i] = v.y;
        out.vz[i] = v.z;
        out.mu[i] = bodies_[i].mu_m3_s2;
        out.radius_m[i] = bodies_[i].radius_m;
        out.body_index[i] = static_cast<uint32_t>(i);
    }
    return true;
}

void compute_gravity_soa(
    const GravitySourcesSoA& sources,
    const double* __restrict x,
    const double* __restrict y,
    const double* __restrict z,
    double* __restrict gx,
    double* __restrict gy,
    double* __restrict gz,
    size_t count) noexcept {
    const uint32_t m = sources.count;
    const double eps2 = sources.softening_sq;

    for (size_t i = 0; i < count; ++i) {
        gx[i] = 0.0;
        gy[i] = 0.0;
        gz[i] = 0.0;
    }

    // Outer loop over gravity sources (M <= 128), inner loop contiguous over entities (SoA):
    // Compiler auto-vectorizes the inner loop cleanly with AVX2/AVX-512 with zero gathers!
    for (uint32_t s = 0; s < m; ++s) {
        const double sx = sources.x[s];
        const double sy = sources.y[s];
        const double sz = sources.z[s];
        const double mu = sources.mu[s];
        if (mu <= 0.0) continue;

        for (size_t i = 0; i < count; ++i) {
            const double dx = sx - x[i];
            const double dy = sy - y[i];
            const double dz = sz - z[i];
            const double r2 = dx * dx + dy * dy + dz * dz + eps2;
            const double inv_r = 1.0 / std::sqrt(r2);
            const double factor = mu * inv_r * inv_r * inv_r;
            gx[i] += dx * factor;
            gy[i] += dy * factor;
            gz[i] += dz * factor;
        }
    }
}

} // namespace cde2::sim
