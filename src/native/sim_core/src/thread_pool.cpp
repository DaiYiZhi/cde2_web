#include "cde2_sim/thread_pool.h"

#include <algorithm>

namespace cde2::sim {

namespace {
thread_local const ThreadPool* g_current_pool = nullptr;
} // namespace

ThreadPool::ThreadPool(uint32_t num_threads) {
    uint32_t target = num_threads;
    if (target == 0) {
        const unsigned hw = std::thread::hardware_concurrency();
        target = hw > 0 ? static_cast<uint32_t>(hw) : 1u;
    }
    total_lanes_ = std::max(1u, target);
    if (total_lanes_ <= 1) return;

    workers_.reserve(total_lanes_ - 1);
    try {
        for (uint32_t lane = 1; lane < total_lanes_; ++lane) {
            workers_.emplace_back([this, lane]() { worker_loop(lane); });
        }
    } catch (...) {
        {
            std::lock_guard<std::mutex> lock(wake_mutex_);
            stopping_ = true;
        }
        wake_cv_.notify_all();
        for (auto& t : workers_) {
            if (t.joinable()) t.join();
        }
        throw;
    }
}

ThreadPool::~ThreadPool() {
    if (workers_.empty()) return;
    {
        std::lock_guard<std::mutex> lock(wake_mutex_);
        stopping_ = true;
    }
    wake_cv_.notify_all();
    for (auto& t : workers_) {
        if (t.joinable()) t.join();
    }
}

void ThreadPool::drain_chunks(uint32_t worker_idx) {
    const size_t total = active_total_;
    const size_t chunk = active_chunk_;
    const RangeFn& fn = *active_fn_;
    for (;;) {
        const size_t begin = next_index_.fetch_add(chunk, std::memory_order_relaxed);
        if (begin >= total) break;
        const size_t end = std::min(begin + chunk, total);
        fn(worker_idx, begin, end);
    }
}

void ThreadPool::worker_loop(uint32_t worker_idx) {
    g_current_pool = this;
    uint64_t seen_gen = 0;
    std::unique_lock<std::mutex> lock(wake_mutex_);
    for (;;) {
        wake_cv_.wait(lock, [&]() { return stopping_ || generation_ != seen_gen; });
        if (stopping_) break;
        seen_gen = generation_;
        const bool participating = worker_idx < active_lanes_;
        lock.unlock();
        if (participating) {
            drain_chunks(worker_idx);
        }
        lock.lock();
        if (participating) {
            --pending_workers_;
            if (pending_workers_ == 0) {
                done_cv_.notify_one();
            }
        }
    }
    g_current_pool = nullptr;
}

void ThreadPool::parallel_for(size_t total_items, size_t chunk_size, const RangeFn& fn) {
    if (total_items == 0) return;
    const size_t chunk = std::max<size_t>(1, chunk_size);
    const size_t num_chunks = (total_items + chunk - 1) / chunk;

    // Avoid deadlock if called nested inside a worker of this same pool.
    // Still slice by `chunk` so callers relying on `end - begin <= chunk_size` always hold!
    if (total_lanes_ <= 1 || num_chunks <= 1 || g_current_pool == this) {
        for (size_t begin = 0; begin < total_items; begin += chunk) {
            const size_t end = std::min(begin + chunk, total_items);
            fn(0u, begin, end);
        }
        return;
    }

    std::lock_guard<std::mutex> dispatch_lock(dispatch_mutex_);
    const uint32_t lanes_needed =
        static_cast<uint32_t>(std::min<size_t>(total_lanes_, num_chunks));

    {
        std::lock_guard<std::mutex> lock(wake_mutex_);
        active_fn_ = &fn;
        active_total_ = total_items;
        active_chunk_ = chunk;
        next_index_.store(0, std::memory_order_relaxed);
        // Lanes are 0..lanes_needed-1; background workers are 1..lanes_needed-1.
        active_lanes_ = lanes_needed;
        pending_workers_ = lanes_needed - 1;
        ++generation_;
    }

    wake_cv_.notify_all();

    // Calling thread participates as worker 0.
    const ThreadPool* prev_pool = g_current_pool;
    g_current_pool = this;
    drain_chunks(0u);
    g_current_pool = prev_pool;

    std::unique_lock<std::mutex> lock(wake_mutex_);
    done_cv_.wait(lock, [&]() { return pending_workers_ == 0; });
    active_fn_ = nullptr;
}

} // namespace cde2::sim
