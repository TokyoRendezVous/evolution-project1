#include "core/job_queue.hpp"

#include <utility>

namespace taskq {

JobQueue::JobQueue(std::function<std::string()> generate_id)
    : generate_id_(std::move(generate_id)) {}

Job JobQueue::submit(std::string type, std::string payload) {
  Job job;
  job.type = std::move(type);
  job.payload = std::move(payload);
  do {
    job.id = generate_id_();
  } while (!try_add(job));
  return job;
}

bool JobQueue::try_add(const Job& job) {
  Job stored = job;
  std::list<QueuedJob> entry;
  entry.push_back({0, job.id});

  const std::lock_guard lock(mutex_);
  const auto [stored_it, inserted] = jobs_.try_emplace(job.id, std::move(stored));
  if (!inserted) return false;

  auto queue_it = queued_by_type_.end();
  try {
    queue_it = queued_by_type_.try_emplace(job.type).first;
  } catch (...) {
    jobs_.erase(stored_it);
    throw;
  }

  // Nothing below can throw: splicing moves the node that was allocated above.
  entry.front().sequence = next_sequence_++;
  queue_it->second.splice(queue_it->second.end(), entry);
  return true;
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
  Job claimed = job;
  claimed.state = JobState::kRunning;

  // Nothing below can throw.
  job.state = JobState::kRunning;
  oldest->second.pop_front();
  if (oldest->second.empty()) queued_by_type_.erase(oldest);
  return claimed;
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
  FinishAttempt attempt{false, job};
  if (job.state != JobState::kRunning) return attempt;
  attempt.finished = true;
  attempt.job.state = state;
  attempt.job.*field = value;

  // Nothing below can throw.
  job.state = state;
  job.*field = std::move(value);
  return attempt;
}

}  // namespace taskq
