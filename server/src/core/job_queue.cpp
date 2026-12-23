#include "core/job_queue.hpp"

#include <utility>

#include "core/job_id.hpp"

namespace taskq {

Job JobQueue::submit(std::string type, std::string payload) {
  Job job;
  job.id = generate_job_id();
  job.type = std::move(type);
  job.payload = std::move(payload);
  Job stored = job;

  const std::lock_guard lock(mutex_);
  queued_by_type_[job.type].push_back({next_sequence_++, job.id});
  jobs_.emplace(job.id, std::move(stored));
  return job;
}

std::optional<Job> JobQueue::claim(const std::vector<std::string>& types) {
  const std::lock_guard lock(mutex_);

  // The oldest job overall is the oldest among the heads of the per-type queues.
  auto oldest = queued_by_type_.end();
  for (const auto& type : types) {
    const auto it = queued_by_type_.find(type);
    if (it == queued_by_type_.end()) continue;
    if (oldest == queued_by_type_.end() ||
        it->second.front().sequence < oldest->second.front().sequence) {
      oldest = it;
    }
  }
  if (oldest == queued_by_type_.end()) return std::nullopt;

  Job& job = jobs_.at(oldest->second.front().id);
  oldest->second.pop_front();
  if (oldest->second.empty()) queued_by_type_.erase(oldest);
  job.state = JobState::kRunning;
  return job;
}

std::optional<FinishAttempt> JobQueue::complete(const std::string& id, std::string result) {
  return finish(id, JobState::kSucceeded, &Job::result, std::move(result));
}

std::optional<FinishAttempt> JobQueue::fail(const std::string& id, std::string error) {
  return finish(id, JobState::kFailed, &Job::error, std::move(error));
}

std::optional<Job> JobQueue::get(const std::string& id) const {
  const std::lock_guard lock(mutex_);
  const auto it = jobs_.find(id);
  if (it == jobs_.end()) return std::nullopt;
  return it->second;
}

std::optional<FinishAttempt> JobQueue::finish(const std::string& id, JobState state,
                                              std::string Job::* field, std::string value) {
  const std::lock_guard lock(mutex_);
  const auto it = jobs_.find(id);
  if (it == jobs_.end()) return std::nullopt;

  Job& job = it->second;
  if (job.state != JobState::kRunning) return FinishAttempt{false, job};
  job.state = state;
  job.*field = std::move(value);
  return FinishAttempt{true, job};
}

}  // namespace taskq
