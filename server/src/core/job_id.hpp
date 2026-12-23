#pragma once

#include <string>

namespace taskq {

// Returns 128 random bits from the operating system or hardware as 32 lowercase hex digits.
std::string generate_job_id();

}  // namespace taskq
