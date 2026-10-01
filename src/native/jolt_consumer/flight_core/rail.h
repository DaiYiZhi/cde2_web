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
#include "../rail_metadata.h"

// Maps the already-open, validated RailTable descriptor, so path replacement
// cannot pair old metadata with a new file. Pages are read-only and OS-shared;
// sampled state/scratch belong exclusively to this simulation.
class Rail {
    void* mapping_ = MAP_FAILED;
    size_t bytes_ = 0, offset_ = 0, frames_ = 0, bodies_ = 0;
    double dt_ = 0, time_ = std::numeric_limits<double>::quiet_NaN();
    bool hermite_ = false;
    double start_ = 0, end_ = 0;
    size_t coefficient_interval_ = std::numeric_limits<size_t>::max();
    std::vector<double> coefficients_;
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
         const double* weights, size_t count, bool hermite=false, double start=0, double end=0)
        : offset_(offset), frames_(frames), bodies_(bodies), dt_(dt),
          hermite_(hermite), start_(start), end_(end), g(gravity), eps2(softening*softening) {
        if (!frames || !bodies || bodies>std::numeric_limits<size_t>::max()/48 ||
            frames>(std::numeric_limits<size_t>::max()-offset)/(bodies*48) ||
            !std::isfinite(dt) || !std::isfinite(g) || g<0 ||
            !std::isfinite(eps2) || softening<0 || (count && (!sources || !weights)))
            throw std::invalid_argument("invalid rail geometry");
        if (hermite_ && !cde2_rail::geometry(frames,dt,start,end))
            throw std::invalid_argument("invalid Hermite rail geometry");
        for (size_t i=0; i<count; ++i) {
            if (sources[i]<0 || static_cast<size_t>(sources[i])>=bodies ||
                !std::isfinite(weights[i]) || weights[i]<=0)
                throw std::invalid_argument("invalid gravity source");
            indices.push_back(sources[i]);
            masses.push_back(weights[i]);
        }
        states.resize(bodies*6);
        if(hermite_) coefficients_.resize(bodies*12);
        struct stat metadata {};
        bytes_ = offset+frames*bodies*48;
        if (offset<12 || fstat(fd, &metadata) || metadata.st_size<0 ||
            static_cast<uint64_t>(metadata.st_size)!=bytes_)
            throw std::invalid_argument("rail size mismatch");
        mapping_ = mmap(nullptr, bytes_, PROT_READ, MAP_PRIVATE, fd, 0);
        if (mapping_==MAP_FAILED) throw std::runtime_error("rail mapping failed");
        uint32_t header;
        std::memcpy(&header, static_cast<const char*>(mapping_)+8, 4);
        if (std::memcmp(mapping_, hermite_?"CDE2TRK2":"CDE2TRK1", 8) || uint64_t(header)+12!=offset_) {
            munmap(mapping_, bytes_);
            mapping_ = MAP_FAILED;
            throw std::invalid_argument("rail header mismatch");
        }
        if(hermite_) {
            try {
                cde2_rail::Metadata meta(std::string(static_cast<const char*>(mapping_)+12,header));
                if(meta.frames!=frames_ || meta.bodies!=bodies_ || meta.dt!=dt_ || meta.start!=start_ || meta.end!=end_)
                    throw std::invalid_argument("Rail ABI configuration differs from file");
            } catch(...) {munmap(mapping_,bytes_);mapping_=MAP_FAILED;throw;}
        }
    }
    Rail(const Rail&) = delete;
    Rail& operator=(const Rail&) = delete;
    ~Rail() { if (mapping_!=MAP_FAILED) munmap(mapping_, bytes_); }
    size_t bodies() const noexcept { return bodies_; }
    // Display queries never alter the force callback's cache or diagnostics.
    bool selected(double t, size_t body, double* out) const noexcept {
        if (!std::isfinite(t) || body>=bodies_) return false;
        cde2_rail::Interval q;
        if (!cde2_rail::interval(t,frames_,dt_,hermite_,start_,end_,q)) return false;
        if (!hermite_ && (q.left==frames_-1 || dt_<=0)) {
            for(size_t j=0;j<6;++j) { out[j]=read(q.left,body*6+j); if(!std::isfinite(out[j])) return false; }
            return true;
        }
        double a[6], b[6];
        for (size_t j=0;j<6;++j) { a[j]=read(q.left,body*6+j); b[j]=read(std::min(q.left+1,frames_-1),body*6+j); }
        return cde2_rail::evaluate(a,b,q,hermite_,out);
    }
    void invalidate() noexcept { time_=std::numeric_limits<double>::quiet_NaN(); }
    bool sample(double t) noexcept {
        if (diagnostics) ++queries;
        if (!std::isfinite(t)) return false;
        if (t==time_) return true;
        if (diagnostics) ++evaluations;
        // A failed query cannot leave a valid same-time cache over partial data.
        invalidate();
        cde2_rail::Interval q;
        if(!cde2_rail::interval(t,frames_,dt_,hermite_,start_,end_,q)) return false;
        if(hermite_ && q.u!=0 && q.u!=1) {
            if(coefficient_interval_!=q.left) {
                for(size_t i=0;i<bodies_;++i) for(size_t j=0;j<3;++j) {
                    double* c=coefficients_.data()+12*i+4*j;
                    cde2_rail::coefficients(read(q.left,i*6+j),read(q.left+1,i*6+j),
                        read(q.left,i*6+j+3),read(q.left+1,i*6+j+3),q.h,c);
                }
                coefficient_interval_=q.left;
            }
            for(size_t i=0;i<bodies_;++i) for(size_t j=0;j<3;++j) {
                const double* c=coefficients_.data()+12*i+4*j;
                cde2_rail::component(c,q.u,q.h,states[6*i+j],states[6*i+j+3]);
                if(!std::isfinite(states[6*i+j]) || !std::isfinite(states[6*i+j+3])) return false;
            }
        } else if(hermite_ || q.left==frames_-1 || dt_<=0) {
            const size_t frame=q.left+(hermite_ && q.u==1?1:0);
            for(size_t j=0;j<bodies_*6;++j) {states[j]=read(frame,j);if(!std::isfinite(states[j])) return false;}
        } else {
            for(size_t j=0;j<bodies_*6;++j) {
                double a=read(q.left,j), b=read(q.left+1,j);
                states[j]=a+(b-a)*q.u;if(!std::isfinite(states[j])) return false;
            }
        }
        time_ = t;
        return true;
    }
};
