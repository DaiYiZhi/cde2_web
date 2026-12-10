#include "flight_core.h"

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <climits>
#include <cmath>
#include <cstring>
#include <endian.h>
#include <limits>
#include <poll.h>
#include <sys/socket.h>
#include <sys/uio.h>

namespace {
using Clock = std::chrono::steady_clock;

int send_parts(int fd, iovec* parts, size_t count, Clock::time_point start, int64_t timeout_ms) {
    while (count) {
        int wait_ms = -1;
        if (timeout_ms > 0) {
            const auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(Clock::now() - start).count();
            if (elapsed >= timeout_ms) return ETIMEDOUT;
            wait_ms = int(std::min<int64_t>(timeout_ms - elapsed, INT_MAX));
        }
        msghdr msg{};
        msg.msg_iov = parts;
        msg.msg_iovlen = count;
        const ssize_t written = sendmsg(fd, &msg, MSG_DONTWAIT | MSG_NOSIGNAL);
        if (written < 0) {
            const int error = errno;
            if (error == EINTR) continue;
            if ((error != EAGAIN && error != EWOULDBLOCK) || timeout_ms == 0) return error;
            pollfd entry{fd, POLLOUT, 0};
            if (poll(&entry, 1, wait_ms) < 0 && errno != EINTR) return errno;
            continue;
        }
        if (written == 0) return EPIPE;
        size_t consumed = static_cast<size_t>(written);
        while (count && consumed >= parts->iov_len) {
            consumed -= parts->iov_len;
            ++parts;
            --count;
        }
        if (consumed) {
            parts->iov_base = static_cast<char*>(parts->iov_base) + consumed;
            parts->iov_len -= consumed;
        }
    }
    return 0;
}
} // namespace

int cde2_fc_send_godot_positions(int fd, const double* xyz, size_t count,
                                 const char* state_line, size_t state_size, int64_t timeout_ms) {
    static_assert(sizeof(double) == 8 && std::numeric_limits<double>::is_iec559);
    if (fd < 0) return EBADF;
    if ((!xyz && count) || timeout_ms < -1) return EINVAL;
    if (!state_line || !state_size || state_line[state_size - 1] != '\n') return EINVAL;
    if (count > UINT32_MAX || count > SIZE_MAX / (3 * sizeof(double))) return EOVERFLOW;
    const size_t values = count * 3;
    for (size_t i = 0; i < values; ++i) {
        if (!std::isfinite(xyz[i])) return EDOM;
    }
    unsigned char header[8] = {'G', '3', 'P', '1'};
    const uint32_t wire_count = htole32(static_cast<uint32_t>(count));
    std::memcpy(header + 4, &wire_count, sizeof(wire_count));
    const auto start = Clock::now();
    iovec state{const_cast<char*>(state_line), state_size};
#if __BYTE_ORDER == __LITTLE_ENDIAN
    // sendmsg borrows the immutable NumPy storage until this call returns.
    iovec parts[] = {{header, sizeof(header)}, {const_cast<double*>(xyz), values * sizeof(double)}, state};
    return send_parts(fd, parts, 3, start, timeout_ms);
#else
    iovec prefix{header, sizeof(header)};
    int error = send_parts(fd, &prefix, 1, start, timeout_ms);
    for (size_t i = 0; !error && i < values;) {
        uint64_t scratch[512];
        const size_t chunk = std::min<size_t>(512, values - i);
        for (size_t j = 0; j < chunk; ++j) {
            std::memcpy(&scratch[j], xyz + i + j, sizeof(double));
            scratch[j] = htole64(scratch[j]);
        }
        iovec payload{scratch, chunk * sizeof(double)};
        error = send_parts(fd, &payload, 1, start, timeout_ms);
        i += chunk;
    }
    return error ? error : send_parts(fd, &state, 1, start, timeout_ms);
#endif
}
