#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <limits>
#include <stdexcept>
#include <vector>
#include <sys/mman.h>
#include <sys/stat.h>

// Maps the already-open, validated RailTable descriptor, so path replacement
// cannot pair old metadata with a new file. Pages are read-only and OS-shared;
// sampled state/scratch belong exclusively to this simulation.
class Rail {
    void* mapping_ = MAP_FAILED;
    size_t bytes_ = 0, offset_ = 0, frames_ = 0, bodies_ = 0;
    double dt_ = 0, time_ = std::numeric_limits<double>::quiet_NaN();
    double read(size_t frame, size_t component) const noexcept {
        double result;
        std::memcpy(&result, static_cast<const char*>(mapping_)+offset_+
                    (frame*bodies_*6+component)*sizeof(double), sizeof(double));
        return result;
    }
public:
    double g, eps2;
    bool diagnostics = false;
    uint64_t queries = 0, evaluations = 0;
    std::vector<int32_t> indices;
    std::vector<double> masses, states;
    Rail(int fd, size_t offset, size_t frames, size_t bodies, double dt,
         double gravity, double softening, const int32_t* sources,
         const double* weights, size_t count)
        : offset_(offset), frames_(frames), bodies_(bodies), dt_(dt),
          g(gravity), eps2(softening*softening) {
        if (!frames || !bodies || bodies>std::numeric_limits<size_t>::max()/48 ||
            frames>(std::numeric_limits<size_t>::max()-offset)/(bodies*48) ||
            !std::isfinite(dt) || !std::isfinite(g) || g<0 ||
            !std::isfinite(eps2) || softening<0 || (count && (!sources || !weights)))
            throw std::invalid_argument("invalid rail geometry");
        for (size_t i=0; i<count; ++i) {
            if (sources[i]<0 || static_cast<size_t>(sources[i])>=bodies ||
                !std::isfinite(weights[i]) || weights[i]<=0)
                throw std::invalid_argument("invalid gravity source");
            indices.push_back(sources[i]);
            masses.push_back(weights[i]);
        }
        states.resize(bodies*6);
        struct stat metadata {};
        bytes_ = offset+frames*bodies*48;
        if (offset<12 || fstat(fd, &metadata) || metadata.st_size<0 ||
            static_cast<uint64_t>(metadata.st_size)!=bytes_)
            throw std::invalid_argument("rail size mismatch");
        mapping_ = mmap(nullptr, bytes_, PROT_READ, MAP_PRIVATE, fd, 0);
        if (mapping_==MAP_FAILED) throw std::runtime_error("rail mapping failed");
        uint32_t header;
        std::memcpy(&header, static_cast<const char*>(mapping_)+8, 4);
        if (std::memcmp(mapping_, "CDE2TRK1", 8) || uint64_t(header)+12!=offset_) {
            munmap(mapping_, bytes_);
            mapping_ = MAP_FAILED;
            throw std::invalid_argument("rail header mismatch");
        }
    }
    Rail(const Rail&) = delete;
    Rail& operator=(const Rail&) = delete;
    ~Rail() { if (mapping_!=MAP_FAILED) munmap(mapping_, bytes_); }
    size_t bodies() const noexcept { return bodies_; }
    void invalidate() noexcept { time_=std::numeric_limits<double>::quiet_NaN(); }
    bool sample(double t) noexcept {
        if (diagnostics) ++queries;
        if (!std::isfinite(t)) return false;
        if (t==time_) return true;
        if (diagnostics) ++evaluations;
        double position = frames_<=1 || dt_<=0 ? 0 :
            std::max(0., std::min(t/dt_, static_cast<double>(frames_-1)));
        size_t left = static_cast<size_t>(position);
        double alpha = position-left;
        for (size_t i=0; i<states.size(); ++i) {
            double a = read(left, i);
            double value = left==frames_-1 || frames_<=1 || dt_<=0 ? a :
                a+(read(left+1, i)-a)*alpha;
            if (!std::isfinite(value)) return false;
            states[i] = value;
        }
        time_ = t;
        return true;
    }
};
