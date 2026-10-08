#pragma once
#include <condition_variable>
#include <functional>
#include <thread>

namespace {
// A process owns one bounded pool; no per-craft threads or writable shared
// simulations. The caller is lane zero. Concurrent callers serialize here.
class GroupPool {
    std::mutex invocation_, mutex_;
    std::condition_variable work_, done_;
    std::vector<std::thread> threads_;
    std::function<void(size_t)> task_;
    size_t generation_=0, lanes_=1, count_=0, pending_=0;
    bool stopping_=false;
public:
    GroupPool() {
        try {
            for (size_t lane=1;lane<4;++lane) threads_.emplace_back([this,lane] {
                size_t seen=0;
                std::unique_lock<std::mutex> lock(mutex_);
                while (true) {
                    work_.wait(lock,[&]{return stopping_ || generation_!=seen;});
                    if (stopping_) return;
                    seen=generation_;
                    if (lane>=lanes_) continue;
                    const size_t stride=lanes_, count=count_;
                    lock.unlock();
                    for (size_t i=lane;i<count;i+=stride) task_(i);
                    lock.lock();
                    if (!--pending_) done_.notify_one();
                }
            });
        } catch (...) { stop(); throw; }
    }
    void stop() {
        { std::lock_guard<std::mutex> lock(mutex_); stopping_=true; }
        work_.notify_all();
        for (auto& thread:threads_) if (thread.joinable()) thread.join();
    }
    ~GroupPool() { stop(); }
    void run(size_t count,size_t lanes,std::function<void(size_t)> task) {
        std::lock_guard<std::mutex> invocation(invocation_);
        {
            std::lock_guard<std::mutex> lock(mutex_);
            task_=std::move(task); count_=count; lanes_=lanes; pending_=lanes-1; ++generation_;
        }
        work_.notify_all();
        for (size_t i=0;i<count;i+=lanes) task_(i);
        std::unique_lock<std::mutex> lock(mutex_);
        done_.wait(lock,[&]{return pending_==0;});
        task_=nullptr;
    }
};
}

int cde2_fc_group_api(void* symbol) {
    if (!symbol) return 1;
    try {
        std::lock_guard<std::mutex> guard(api_mutex);
        auto value=reinterpret_cast<decltype(api.independent)>(symbol);
        if (api.independent && api.independent!=value) return 2;
        api.independent=value;
        return 0;
    } catch (...) { return 3; }
}

int cde2_fc_group_advance(reb_simulation* const* sims,size_t count,double target,
                         int record,size_t workers,int32_t* failed) {
    if (!failed) return 1;
    *failed=-1;
    if (!sims || !count || count>256 || !workers || workers>4 ||
        (record!=0 && record!=1) || !api.independent || !api.trajectory_begin || !std::isfinite(target)) return 1;
    size_t particles=0;
    for (size_t i=0;i<count;++i) {
        auto* sim=sims[i]; auto* ctx=context(sim);
        if (!ctx || !ctx->rail || ctx->after || !sim->N || sim->t!=sims[0]->t || target<sim->t ||
            sim->integrator!=reb_simulation::REB_INTEGRATOR_IAS15 || sim->G!=0 ||
            sim->collision!=reb_simulation::REB_COLLISION_NONE || sim->N_var || sim->N_odes ||
            sim->heartbeat || sim->pre_timestep_modifications || sim->post_timestep_modifications ||
            sim->simulationarchive_filename || sim->display_data || sim->server_data) return 1;
        for (size_t j=0;j<i;++j) if (sim==sims[j]) return 1;
        for (unsigned j=0;j<sim->N;++j) if (sim->particles[j].m!=0) return 1;
        particles+=sim->N;
    }
    if (particles>4096) return 12;
    if (target==sims[0]->t) return 0;
    try {
        // Allocate the pool and every checkpoint/staging object before work.
        GroupPool* pool=nullptr;
        if (workers>1) { static GroupPool shared_pool; pool=&shared_pool; }
        std::vector<std::unique_ptr<Transaction>> transactions;
        std::vector<std::shared_ptr<Trajectory>> staged(count);
        std::vector<int> errors(count,0);
        for (size_t i=0;i<count;++i) {
            auto* ctx=context(sims[i]);
            if (int code=cde2_fc_bind(sims[i],nullptr)) return code;
            Observer observer(sims[i],ctx);
            if (observer.error) return 11;
            auto transaction=std::make_unique<Transaction>(sims[i],ctx);
            if (int code=transaction->save()) return code;
            transactions.push_back(std::move(transaction));
            if (record) {
                staged[i]=std::make_shared<Trajectory>();
                // Weight quota by group particle count; the sum never exceeds
                // one 16 MiB staged window for the complete numerical session.
                staged[i]->max_bytes=Trajectory::MAX_BYTES*sims[i]->N/particles;
            }
        }
        auto task=[&](size_t i) noexcept {
            auto* sim=sims[i]; auto* ctx=context(sim);
            try {
                Observer observer(sim,ctx);
                if (observer.error) { errors[i]=11; return; }
                if (record && api.trajectory_begin(sim,Trajectory::observe,staged[i].get())) { errors[i]=11; return; }
                errors[i]=advance_unchecked(sim,ctx,target,true);
                if (record) {
                    api.trajectory_end(sim);
                    if (staged[i]->error) errors[i]=staged[i]->error;
                    // A group may not commit its partial resource boundary
                    // while other groups commit a different time.
                    else if (staged[i]->stopped && sim->t<target) errors[i]=12;
                    else if (staged[i]->stopped && errors[i]==20+REB_STATUS_USER) {
                        errors[i]=0; sim->status=REB_STATUS_SUCCESS; sim->dt=staged[i]->resume_dt;
                    }
                }
                if (!errors[i] && sim->t!=target) errors[i]=13;
            } catch (...) {
                if (record) api.trajectory_end(sim);
                errors[i]=3;
            }
        };
        if (pool) pool->run(count,std::min(count,workers),task);
        else for (size_t i=0;i<count;++i) task(i);
        int error=0;
        for (size_t i=0;i<count;++i) if (errors[i]) { error=errors[i]; *failed=int32_t(i); break; }
        if (error) {
            for (auto& transaction:transactions) if (transaction->rollback(error)==10) error=10;
            return error;
        }
        // No allocation or fallible operation beyond the common commit point.
        if (record) for (size_t i=0;i<count;++i) {
            auto* ctx=context(sims[i]);
            for (const auto& step:staged[i]->steps) for (double value:{step.begin,step.end}) {
                uint64_t bits; std::memcpy(&bits,&value,sizeof(bits));
                ctx->trajectory_hash=(ctx->trajectory_hash^bits)*1099511628211ULL;
            }
            ctx->trajectory_steps+=staged[i]->steps.size();
            ctx->trajectory=std::move(staged[i]);
        }
        return 0;
    } catch (...) { return 3; }
}
