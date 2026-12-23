#pragma once

#include <string>
#include <string_view>

namespace taskq {

enum class JobState { kQueued, kRunning, kSucceeded, kFailed };

// Returns the state name used in the public API.
std::string_view to_string(JobState state);

struct Job {
  std::string id;
  std::string type;
  JobState state = JobState::kQueued;
  // Opaque to the queue: stored and returned unchanged.
  std::string payload;
  // Opaque like the payload. Meaningful only when the state is kSucceeded.
  std::string result;
  // Meaningful only when the state is kFailed.
  std::string error;
};

}  // namespace taskq
