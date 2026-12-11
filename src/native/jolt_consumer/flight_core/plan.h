#pragma once
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <stdexcept>
#include <vector>

struct FCThrustKey { double t, value; };
struct FCDirectionKey { double t, x, y, z; };
struct FCSegment {
    double start, duration, isp, dv;
    uint32_t kind, mode, frame;
    int32_t reference;
    double vector[3], point[3];
    uint32_t thrust_offset, thrust_count, direction_offset, direction_count;
};
static_assert(sizeof(FCSegment)==112 && sizeof(FCThrustKey)==16 && sizeof(FCDirectionKey)==32);
using Vec = std::array<double, 3>;
inline Vec plus(Vec a, Vec b) noexcept { return {a[0]+b[0], a[1]+b[1], a[2]+b[2]}; }
inline Vec times(Vec a, double k) noexcept { return {a[0]*k, a[1]*k, a[2]*k}; }
inline double dot(Vec a, Vec b) noexcept { return a[0]*b[0]+a[1]*b[1]+a[2]*b[2]; }
inline Vec cross(Vec a, Vec b) noexcept {
    return {a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]};
}
inline bool normalize(Vec& a) noexcept {
    double n=std::hypot(a[0],a[1],a[2]);
    if (!std::isfinite(n) || n<=1e-14) return false;
    a=times(a,1/n);
    return true;
}
struct Segment {
    FCSegment data;
    std::vector<FCThrustKey> thrust;
    std::vector<FCDirectionKey> direction;
    std::vector<double> integral;
    double end_at(double epoch) const noexcept { return epoch+(data.start+data.duration); }
    double elapsed_at(double now,double epoch) const noexcept {
        if (now>=end_at(epoch)) return data.duration;
        return std::max(0.,now-(epoch+data.start));
    }
    double thrust_at(double t) const noexcept {
        if (thrust.empty()) return 0;
        t=std::clamp(t,0.,data.duration);
        auto end=std::lower_bound(thrust.begin()+1,thrust.end(),t,
            [](const auto& key,double value) { return key.t<value; });
        if (end==thrust.end()) return thrust.back().value;
        const auto& a=*(end-1);
        return a.value+(end->value-a.value)*(t-a.t)/(end->t-a.t);
    }
    double impulse(double t) const noexcept {
        if (thrust.empty()) return 0;
        t=std::clamp(t,0.,data.duration);
        auto end=std::lower_bound(thrust.begin()+1,thrust.end(),t,
            [](const auto& key,double value) { return key.t<value; });
        if (end==thrust.end()) return integral.back();
        size_t i=static_cast<size_t>(end-thrust.begin()-1);
        const auto& a=thrust[i];
        double dt=t-a.t;
        return integral[i]+(a.value*dt+.5*(end->value-a.value)*dt*dt/(end->t-a.t));
    }
    int direction_at(double elapsed,Vec position,Vec velocity,const double* reference,Vec& result) const noexcept {
        if (data.mode==1) { // SI target point
            result=plus({data.point[0],data.point[1],data.point[2]},times(position,-1));
            return normalize(result) ? 0 : 6;
        }
        result={data.vector[0],data.vector[1],data.vector[2]};
        if (data.mode==2) { // spherical unit-vector curve
            if (direction.empty()) return 4;
            const auto& last=direction.back();
            result={last.x,last.y,last.z};
            if (elapsed<=direction.front().t) {
                const auto& first=direction.front(); result={first.x,first.y,first.z};
            } else {
                auto end=std::lower_bound(direction.begin()+1,direction.end(),elapsed,
                    [](const auto& key,double value) { return key.t<value; });
                if (end!=direction.end()) {
                    const auto& a=*(end-1);
                    Vec av{a.x,a.y,a.z},bv{end->x,end->y,end->z};
                    double f=(elapsed-a.t)/(end->t-a.t), cosine=std::clamp(dot(av,bv),-1.,1.);
                    if (cosine < -1.+1e-10) return 7;
                    if (cosine > 1.-1e-10) {
                        result=plus(times(av,1-f),times(bv,f));
                        if (!normalize(result)) return 6;
                    } else {
                        double angle=std::acos(cosine),sine=std::sin(angle);
                        result=plus(times(av,std::sin((1-f)*angle)/sine),times(bv,std::sin(f*angle)/sine));
                    }
                }
            }
        }
        if (data.frame) {
            if (!reference) return 8;
            Vec r=plus(position,times({reference[0],reference[1],reference[2]},-1));
            Vec v=plus(velocity,times({reference[3],reference[4],reference[5]},-1));
            Vec radial=r,normal=cross(r,v),first,second,third;
            if (!normalize(radial) || !normalize(normal)) return 6;
            if (data.frame==1) {
                first=radial; second=cross(normal,radial); third=normal;
                if (!normalize(second)) return 6;
            } else {
                first=v; second=normal;
                if (!normalize(first)) return 6;
                third=cross(first,normal);
                if (!normalize(third)) return 6;
            }
            result=plus(plus(times(first,result[0]),times(second,result[1])),times(third,result[2]));
        }
        return normalize(result) ? 0 : 6;
    }
};
class PlanGeometry {
public:
    std::vector<Segment> segments;
    std::vector<double> starts,events;
    PlanGeometry(const FCSegment* input,size_t count,const FCThrustKey* thrust,size_t nt,
                 const FCDirectionKey* direction,size_t nd) {
        if (!input || !count || count>128 || (nt && !thrust) || (nd && !direction))
            throw std::invalid_argument("invalid plan buffers");
        for (size_t i=0;i<count;++i) {
            auto d=input[i];
            if (!std::isfinite(d.start) || d.start<0 || !std::isfinite(d.duration) || d.duration<0 ||
                !std::isfinite(d.isp) || d.isp<=0 || !std::isfinite(d.dv) || d.dv<0 ||
                !std::isfinite(d.start+d.duration) || d.kind>1 || d.mode>2 || d.frame>2 ||
                (d.kind==0 && d.duration!=0) || (d.kind==1 && d.duration<=0) ||
                (i && d.start<segments.back().data.start+segments.back().data.duration) ||
                d.thrust_count>256 || d.direction_count>256 ||
                d.thrust_offset>nt || d.thrust_count>nt-d.thrust_offset ||
                d.direction_offset>nd || d.direction_count>nd-d.direction_offset)
                throw std::invalid_argument("invalid segment");
            for (size_t j=0;j<3;++j)
                if (!std::isfinite(d.vector[j]) || !std::isfinite(d.point[j]))
                    throw std::invalid_argument("invalid direction");
            Segment s;
            s.data=d;
            if (d.thrust_count) s.thrust.assign(thrust+d.thrust_offset,thrust+d.thrust_offset+d.thrust_count);
            if (d.direction_count) s.direction.assign(direction+d.direction_offset,direction+d.direction_offset+d.direction_count);
            if ((d.kind && s.thrust.size()<2) || (d.mode==2 && s.direction.size()<2))
                throw std::invalid_argument("missing keys");
            double total=0;
            for (size_t j=0;j<s.thrust.size();++j) {
                const auto& key=s.thrust[j];
                if (!std::isfinite(key.t) || !std::isfinite(key.value) || key.value<0 ||
                    key.t<0 || key.t>d.duration || (j && key.t<=s.thrust[j-1].t))
                    throw std::invalid_argument("invalid thrust keys");
                if (j) {
                    const auto& a=s.thrust[j-1]; double dt=key.t-a.t;
                    total+=a.value*dt+.5*(key.value-a.value)*dt*dt/(key.t-a.t);
                }
                s.integral.push_back(total);
                events.push_back(d.start+key.t);
            }
            for (size_t j=0;j<s.direction.size();++j) {
                const auto& key=s.direction[j];
                if (!std::isfinite(key.t) || !std::isfinite(key.x) || !std::isfinite(key.y) || !std::isfinite(key.z) ||
                    key.t<0 || key.t>d.duration || (j && key.t<=s.direction[j-1].t))
                    throw std::invalid_argument("invalid direction keys");
                events.push_back(d.start+key.t);
            }
            if (d.kind && (s.thrust.front().t!=0 || s.thrust.back().t!=d.duration))
                throw std::invalid_argument("uncovered thrust curve");
            if (d.mode==2 && (s.direction.front().t!=0 || s.direction.back().t!=d.duration))
                throw std::invalid_argument("uncovered direction curve");
            starts.push_back(d.start);
            events.push_back(d.start); events.push_back(d.start+d.duration);
            segments.push_back(std::move(s));
        }
        std::sort(events.begin(),events.end());
        events.erase(std::unique(events.begin(),events.end()),events.end());
    }
    int index(double now,double epoch,bool left=false) const noexcept {
        // A left limit includes a closing burn and excludes impulses at now.
        auto it=left ? std::lower_bound(starts.begin(),starts.end(),now,
                           [epoch](double start,double time) { return epoch+start<time; })
                     : std::upper_bound(starts.begin(),starts.end(),now,
                           [epoch](double time,double start) { return time<epoch+start; });
        return static_cast<int>(it-starts.begin())-1;
    }
    double next(double now,double start,double target) const noexcept {
        // Compare event epochs in absolute time, including at large epochs.
        auto it=std::upper_bound(events.begin(),events.end(),now,
            [start](double value,double event) { return value<start+event; });
        return it==events.end() ? target : std::min(target,start+*it);
    }
};

class Plan : public PlanGeometry {
public:
    static constexpr double g0=9.80665;
    double fuel,dry;
    std::vector<double> after,before;
    Plan(const FCSegment* input,size_t count,const FCThrustKey* thrust,size_t nt,
         const FCDirectionKey* direction,size_t nd,double fuel_kg,double dry_kg)
        : PlanGeometry(input,count,thrust,nt,direction,nd),fuel(fuel_kg),dry(dry_kg) {
        if (!std::isfinite(fuel) || fuel<0 || !std::isfinite(dry) || dry<=0)
            throw std::invalid_argument("invalid plan masses");
        double mass=dry+fuel;
        for (const auto& s : segments) {
            before.push_back(mass);
            if (!s.data.kind) mass*=std::exp(-s.data.dv/(s.data.isp*g0));
            else mass-=s.integral.back()/(s.data.isp*g0);
            if (!std::isfinite(mass) || mass<dry-1e-9) throw std::invalid_argument("insufficient fuel");
            after.push_back(mass);
        }
    }
    double remaining(double now,double epoch,bool left=false) const noexcept {
        int i=index(now,epoch,left);
        if (i<0) return fuel;
        const auto& s=segments[i];
        double m=after[i];
        if (s.data.kind && now<s.end_at(epoch))
            m=before[i]-s.impulse(s.elapsed_at(now,epoch))/(s.data.isp*g0);
        return fuel-std::min(fuel,std::max(0.,dry+fuel-m));
    }
};
