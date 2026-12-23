#include "core/job_id.hpp"

#include <cstdint>
#include <limits>
#include <random>

namespace taskq {

std::string generate_job_id() {
  static_assert(std::random_device::min() == 0 &&
                std::random_device::max() == std::numeric_limits<std::uint32_t>::max());
  constexpr char kHexDigits[] = "0123456789abcdef";

  // Every bit comes straight from the device: seeding a PRNG would make ids predictable.
  thread_local std::random_device device;
  std::string id;
  id.reserve(32);
  for (int word = 0; word < 4; ++word) {
    const std::uint32_t bits = device();
    for (int shift = 28; shift >= 0; shift -= 4) id += kHexDigits[(bits >> shift) & 0xF];
  }
  return id;
}

}  // namespace taskq
