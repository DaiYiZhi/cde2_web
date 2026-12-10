#include "flight_core.h"

#include <algorithm>
#include <charconv>
#include <cmath>
#include <limits>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

namespace {
// Shortest round-trippable JSON double. Preserve the floating type of integral
// doubles (including -0.0) for clients that distinguish JSON ints and floats.
void append_double(std::string& out, double value) {
    if (!std::isfinite(value)) throw std::domain_error("Non-finite display value");
    char text[48];
    auto [end, error] = std::to_chars(text, text + sizeof(text), value, std::chars_format::general);
    if (error != std::errc{}) throw std::length_error("Display value conversion failed");
    out.append(text, end);
    if (std::find(text, end, '.') == end && std::find(text, end, 'e') == end) out += ".0";
}

constexpr const char* position_keys[] = {
    "\"x\":", ",\"y\":", ",\"z\":", ",\"vx\":", ",\"vy\":", ",\"vz\":"
};
constexpr const char* acceleration_keys[] = {",\"ax\":", ",\"ay\":", ",\"az\":"};
constexpr const char* gravity_keys[] = {",\"gax\":", ",\"gay\":", ",\"gaz\":"};
// Same physical layout as cde2_fc_display: fourteen orbital fields then gravity.
constexpr const char* orbit_keys[] = {
    "\"a\":", ",\"e\":", ",\"inc\":", ",\"Omega\":", ",\"omega\":", ",\"f\":", ",\"P\":",
    ",\"n\":", ",\"h\":", ",\"d\":", ",\"v\":", ",\"rhill\":", ",\"r_peri\":", ",\"r_apo\":"
};
constexpr const char* zero_thrust = ",\"ngax\":0.0,\"ngay\":0.0,\"ngaz\":0.0";
}

int cde2_fc_display_json(const Cde2DisplayBody* catalog, const double* rows, size_t count,
                         double g, const Cde2DisplayThrust* thrust, const char* header_prefix,
                         Cde2DisplayJson* result) {
    if (!result) return 1;
    *result = {};
    if (!header_prefix || (count && (!catalog || !rows)) ||
        count > std::numeric_limits<size_t>::max() / 17) return 1;
    try {
        std::vector<double> states(count * 7), diagnostics(count * 17);
        std::vector<int32_t> ids(count);
        for (size_t i = 0; i < count; ++i) {
            const auto& body = catalog[i];
            if (!body.prefix || body.sorted_row >= count || body.gravity_row >= count) return 1;
            auto* state = states.data() + 7 * body.sorted_row;
            std::copy_n(rows + 6 * i, 6, state);
            state[6] = body.mass;
            ids[body.sorted_row] = body.id_group;
        }
        int error = cde2_fc_display(states.data(), ids.data(), count, g, 0.0, 0, 3,
                                    diagnostics.data(), diagnostics.size());
        if (error) return error;

        auto output = std::make_unique<std::string>(header_prefix);
        for (size_t i = 0; i < count; ++i) {
            const auto& body = catalog[i];
            if (i) *output += ',';
            *output += body.prefix;
            const double* orbit = diagnostics.data() + 17 * body.sorted_row;
            const double* gravity = diagnostics.data() + 17 * body.gravity_row + 14;
            for (size_t k = 0; k < 6; ++k) {
                *output += position_keys[k];
                append_double(*output, rows[6 * i + k]);
            }
            for (size_t k = 0; k < 3; ++k) {
                *output += acceleration_keys[k];
                append_double(*output, gravity[k] + (thrust ? thrust[i].acceleration[k] : 0.0));
            }
            for (size_t k = 0; k < 3; ++k) {
                *output += gravity_keys[k];
                append_double(*output, gravity[k]);
            }
            *output += thrust && thrust[i].json_fields ? thrust[i].json_fields : zero_thrust;
            *output += ",\"orbit\":{";
            for (size_t k = 0; k < 14; ++k) {
                *output += orbit_keys[k];
                if (std::isfinite(orbit[k])) append_double(*output, orbit[k]);
                else *output += "null";
            }
            *output += "}}";
        }
        *output += "]}";
        result->data = output->data();
        result->size = output->size();
        result->owner = output.release();
        return 0;
    } catch (const std::domain_error&) {
        return 9;
    } catch (...) {
        return 3;
    }
}

void cde2_fc_display_json_free(void* owner) {
    delete static_cast<std::string*>(owner);
}
