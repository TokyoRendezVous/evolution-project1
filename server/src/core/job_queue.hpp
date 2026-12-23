#pragma once

#include <cstdint>
#include <functional>
#include <list>
#include <mutex>
#include <optional>
#include <string>
#include <unordered_map>
#include <vector>

#include "core/job.hpp"
#include "core/job_id.hpp"

namespace taskq {

// The outcome of trying to finish a job that exists.
struct FinishAttempt {
  // False if the job was not running, in which case it is unchanged.
  bool finished = false;
  // The job after the attempt.
  Job job;
};

// An in-memory job queue. All methods are thread-safe and return copies. If a method throws, for
// example because memory runs out, the queue is unchanged.
class JobQueue {
 public:
  // The id generator is called without holding the lock, possibly by several threads at once.
  explicit JobQueue(std::function<std::string()> generate_id = generate_job_id);

  // Adds a queued job with a new random id.
  Job submit(std::string type, std::string payload);

  // Moves the oldest queued job with one of the given types to running and returns it.
  // Returns nullopt if there is none.
  std::optional<Job> claim(const std::vector<std::string>& types);

  // Moves a running job to succeeded or failed. Returns nullopt if no job has the id.
  std::optional<FinishAttempt> complete(const std::string& id, std::string result);
  std::optional<FinishAttempt> fail(const std::string& id, std::string error);

  // Returns nullopt if no job has the id.
  std::optional<Job> get(const std::string& id) const;

 private:
  struct QueuedJob {
    std::uint64_t sequence;
    std::string id;
  };

  // Returns false, without adding the job, if its id is taken.
  bool try_add(const Job& job);

  std::optional<FinishAttempt> finish(const std::string& id, JobState state,
                                      std::string Job::* field, std::string value);

  const std::function<std::string()> generate_id_;
  mutable std::mutex mutex_;
  std::uint64_t next_sequence_ = 0;
  std::unordered_map<std::string, Job> jobs_;
  // Queued jobs by type, oldest first. A type without queued jobs has no entry.
  std::unordered_map<std::string, std::list<QueuedJob>> queued_by_type_;
};

}  // namespace taskq
