#pragma once

#include <string_view>

namespace taskq {

enum class JobState { kQueued, kRunning, kSucceeded, kFailed };

// Returns the state name used in the public API.
std::string_view to_string(JobState state);

}  // namespace taskq
