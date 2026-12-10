#pragma once

#include <atomic>
#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <mutex>
#include <thread>
#include <vector>

#include "cde2_sim/types.h"

namespace cde2::sim {

/// Explicitly owned, full-core parallel execution pool with dynamic chunk claiming.
///
/// Architectural invariants:
/// 1. NEVER a process-global static singleton (avoids fork() UB/deadlock and
///    cross-world serialization).
/// 2. NO 4-thread cap: scales to all logical cores requested in SimConfig.
/// 3. Dynamic atomic chunk claiming (`fetch_add`) handles heavy IAS/adaptive-step
///    load imbalance between burning missiles and coasting ships.
/// 4. Per-worker scratch slots are cache-line aligned to prevent false sharing.
class ThreadPool {
public:
    explicit ThreadPool(uint32_t num_threads = 0);
    ~ThreadPool();

    ThreadPool(const ThreadPool&) = delete;
    ThreadPool& operator=(const ThreadPool&) = delete;

    uint32_t thread_count() const noexcept { return total_lanes_; }

    /// Execute `fn(worker_index, begin, end)` over `[0, total_items)` in dynamically
    /// claimed chunks of size `chunk_size`. Calling thread participates as worker 0.
    /// Safe for nested sequential fallback if called from inside a worker thread.
    using RangeFn = std::function<void(uint32_t worker_idx, size_t begin, size_t end)>;
    void parallel_for(size_t total_items, size_t chunk_size, const RangeFn& fn);

    /// Run `count` independent tasks (`fn(worker_idx, task_idx)`) with dynamic claiming.
    template <typename Fn>
    void parallel_tasks(size_t count, size_t chunk_size, Fn&& fn) {
        if (count == 0) return;
        const size_t step = chunk_size == 0 ? 1 : chunk_size;
        if (total_lanes_ <= 1 || count <= step) {
            for (size_t i = 0; i < count; ++i) fn(0u, i);
            return;
        }
        parallel_for(count, step, [&](uint32_t worker, size_t begin, size_t end) {
            for (size_t i = begin; i < end; ++i) fn(worker, i);
        });
    }

private:
    void worker_loop(uint32_t worker_idx);
    void drain_chunks(uint32_t worker_idx);

    uint32_t total_lanes_ = 1;
    std::vector<std::thread> workers_;

    // Serializes concurrent top-level parallel_for calls on THIS pool instance only.
    std::mutex dispatch_mutex_;

    std::mutex wake_mutex_;
    std::condition_variable wake_cv_;
    std::condition_variable done_cv_;

    const RangeFn* active_fn_ = nullptr;
    size_t active_total_ = 0;
    size_t active_chunk_ = 1;
    uint64_t generation_ = 0;
    uint32_t active_lanes_ = 1;
    uint32_t pending_workers_ = 0;
    bool stopping_ = false;

    alignas(kCacheLineBytes) std::atomic<size_t> next_index_{0};
};

} // namespace cde2::sim
