#include "core/job_queue.hpp"

#include <gtest/gtest.h>

#include <algorithm>
#include <atomic>
#include <functional>
#include <latch>
#include <map>
#include <new>
#include <set>
#include <string>
#include <thread>
#include <vector>

#include "allocation_failure.hpp"

namespace taskq {
namespace {

void expect_same_job(const Job& actual, const Job& expected) {
  EXPECT_EQ(actual.id, expected.id);
  EXPECT_EQ(actual.type, expected.type);
  EXPECT_EQ(actual.state, expected.state);
  EXPECT_EQ(actual.payload, expected.payload);
  EXPECT_EQ(actual.result, expected.result);
  EXPECT_EQ(actual.error, expected.error);
}

// Long enough that std::string must allocate, so that copying can fail.
std::string long_text(const std::string& text) { return text + std::string(64, '-'); }

// Runs `attempt(n)` for n = 0, 1, ... until it returns true, meaning that its operation succeeded
// although the allocation after the first n would have failed.
void fail_each_allocation(const std::function<bool(int)>& attempt) {
  int n = 0;
  while (!attempt(n)) {
    ASSERT_FALSE(::testing::Test::HasFailure()) << "allocation " << n;
    ASSERT_LT(++n, 1000);
  }
  // Otherwise nothing was tested.
  EXPECT_GT(n, 0);
}

// Returns false if the operation ran out of memory.
template <typename Operation>
bool succeeds_with_allocations(int allowed, const Operation& operation) {
  const FailAllocationsAfter guard(allowed);
  try {
    operation();
    return true;
  } catch (const std::bad_alloc&) {
    return false;
  }
}

TEST(JobQueueTest, SubmitCreatesQueuedJob) {
  JobQueue queue;
  const Job job = queue.submit("a", "opaque, not JSON");
  EXPECT_EQ(job.id.size(), 32u);
  EXPECT_EQ(job.type, "a");
  EXPECT_EQ(job.state, JobState::kQueued);
  EXPECT_EQ(job.payload, "opaque, not JSON");

  const auto stored = queue.get(job.id);
  ASSERT_TRUE(stored);
  expect_same_job(*stored, job);
}

TEST(JobQueueTest, CompleteMovesRunningJobToSucceeded) {
  JobQueue queue;
  const std::string id = queue.submit("a", "1").id;
  const auto claimed = queue.claim({"a"});
  ASSERT_TRUE(claimed);
  EXPECT_EQ(claimed->id, id);
  EXPECT_EQ(claimed->state, JobState::kRunning);
  EXPECT_EQ(queue.get(id)->state, JobState::kRunning);

  const auto attempt = queue.complete(id, "2");
  ASSERT_TRUE(attempt);
  EXPECT_TRUE(attempt->finished);
  EXPECT_EQ(attempt->job.state, JobState::kSucceeded);
  EXPECT_EQ(attempt->job.payload, "1");
  EXPECT_EQ(attempt->job.result, "2");
  expect_same_job(*queue.get(id), attempt->job);
}

TEST(JobQueueTest, FailMovesRunningJobToFailed) {
  JobQueue queue;
  const std::string id = queue.submit("a", "1").id;
  ASSERT_TRUE(queue.claim({"a"}));

  const auto attempt = queue.fail(id, "boom");
  ASSERT_TRUE(attempt);
  EXPECT_TRUE(attempt->finished);
  EXPECT_EQ(attempt->job.state, JobState::kFailed);
  EXPECT_EQ(attempt->job.error, "boom");
  expect_same_job(*queue.get(id), attempt->job);
}

TEST(JobQueueTest, UnknownIdIsNotFound) {
  JobQueue queue;
  queue.submit("a", "1");
  EXPECT_FALSE(queue.get("missing"));
  EXPECT_FALSE(queue.complete("missing", "1"));
  EXPECT_FALSE(queue.fail("missing", "1"));
}

TEST(JobQueueTest, OnlyRunningJobsCanBeFinished) {
  JobQueue queue;
  const auto expect_rejected = [&queue](const std::string& id) {
    const auto before = queue.get(id);
    ASSERT_TRUE(before);
    for (const auto& attempt : {queue.complete(id, "new"), queue.fail(id, "new")}) {
      ASSERT_TRUE(attempt);
      EXPECT_FALSE(attempt->finished);
      expect_same_job(attempt->job, *before);
    }
    expect_same_job(*queue.get(id), *before);
  };

  const std::string first = queue.submit("a", "1").id;
  expect_rejected(first);
  // The rejected attempts must not have taken the job out of the queue.
  ASSERT_EQ(queue.claim({"a"})->id, first);
  queue.complete(first, "old");
  expect_rejected(first);

  const std::string second = queue.submit("a", "1").id;
  ASSERT_EQ(queue.claim({"a"})->id, second);
  queue.fail(second, "old");
  expect_rejected(second);

  EXPECT_FALSE(queue.claim({"a"}));
}

TEST(JobQueueTest, ClaimsInSubmissionOrderAcrossTypes) {
  JobQueue queue;
  std::vector<std::string> submitted;
  for (const auto* type : {"b", "a", "a", "b", "a"}) {
    submitted.push_back(queue.submit(type, "1").id);
  }
  // The order and duplicates of the requested types have no effect.
  EXPECT_EQ(queue.claim({"a", "b"})->id, submitted[0]);
  EXPECT_EQ(queue.claim({"b", "a"})->id, submitted[1]);
  EXPECT_EQ(queue.claim({"b", "a", "b"})->id, submitted[2]);
  EXPECT_EQ(queue.claim({"a", "a", "b"})->id, submitted[3]);
  EXPECT_EQ(queue.claim({"a", "b"})->id, submitted[4]);
  EXPECT_FALSE(queue.claim({"a", "b"}));
}

TEST(JobQueueTest, ClaimSkipsOtherTypes) {
  JobQueue queue;
  const std::string first = queue.submit("a", "1").id;
  const std::string second = queue.submit("b", "1").id;
  EXPECT_FALSE(queue.claim({"c", "A"}));
  EXPECT_FALSE(queue.claim({}));
  EXPECT_EQ(queue.claim({"c", "b"})->id, second);
  EXPECT_FALSE(queue.claim({"b"}));
  EXPECT_EQ(queue.get(first)->state, JobState::kQueued);
  EXPECT_EQ(queue.claim({"a"})->id, first);
}

TEST(JobQueueTest, ConcurrentClaimsTakeEveryJobExactlyOnce) {
  constexpr int kProducers = 4;
  constexpr int kJobsPerProducer = 500;
  constexpr int kWorkers = 8;
  constexpr int kTotal = kProducers * kJobsPerProducer;

  JobQueue queue;
  std::vector<std::vector<std::string>> submitted(kProducers);
  std::vector<std::vector<Job>> claimed(kWorkers);
  std::atomic<int> producers_left = kProducers;
  std::latch start(kProducers + kWorkers);
  std::vector<std::thread> threads;

  for (int p = 0; p < kProducers; ++p) {
    threads.emplace_back([&, p] {
      start.arrive_and_wait();
      for (int i = 0; i < kJobsPerProducer; ++i) {
        submitted[p].push_back(queue.submit(i % 2 == 0 ? "a" : "b", std::to_string(p)).id);
      }
      --producers_left;
    });
  }
  for (int w = 0; w < kWorkers; ++w) {
    threads.emplace_back([&, w] {
      start.arrive_and_wait();
      while (true) {
        // Read before claiming, so that an empty queue afterwards is really drained.
        const bool all_submitted = producers_left == 0;
        if (auto job = queue.claim({"a", "b"})) {
          claimed[w].push_back(std::move(*job));
        } else if (all_submitted) {
          return;
        } else {
          std::this_thread::yield();
        }
      }
    });
  }
  for (auto& thread : threads) thread.join();

  std::map<std::string, int> position;
  for (const auto& ids : submitted) {
    for (int i = 0; i < kJobsPerProducer; ++i) position.emplace(ids[i], i);
  }
  ASSERT_EQ(position.size(), static_cast<std::size_t>(kTotal));

  std::set<std::string> unique;
  int total = 0;
  for (const auto& jobs : claimed) {
    // Each worker must see the jobs of one producer in the order they were submitted.
    std::map<std::string, int> last;
    for (const auto& job : jobs) {
      ++total;
      unique.insert(job.id);
      ASSERT_TRUE(position.contains(job.id));
      const auto [it, first] = last.try_emplace(job.payload, position[job.id]);
      if (!first) {
        EXPECT_LT(it->second, position[job.id]);
        it->second = position[job.id];
      }
    }
  }
  EXPECT_EQ(total, kTotal);
  EXPECT_EQ(unique.size(), static_cast<std::size_t>(kTotal));
}

TEST(JobQueueTest, ConcurrentReportsFinishJobOnce) {
  constexpr int kThreads = 8;
  JobQueue queue;
  for (int round = 0; round < 50; ++round) {
    const std::string id = queue.submit("a", "1").id;
    ASSERT_TRUE(queue.claim({"a"}));

    std::atomic<int> finished = 0;
    std::latch start(kThreads);
    std::vector<std::thread> threads;
    for (int t = 0; t < kThreads; ++t) {
      threads.emplace_back([&, t] {
        start.arrive_and_wait();
        const auto attempt = t % 2 == 0 ? queue.complete(id, "r") : queue.fail(id, "e");
        if (attempt && attempt->finished) ++finished;
      });
    }
    for (auto& thread : threads) thread.join();
    EXPECT_EQ(finished, 1);
  }
}

TEST(JobQueueTest, SubmitRetriesWhenIdIsTaken) {
  const std::vector<std::string> ids = {"x", "x", "x", "y"};
  std::size_t next = 0;
  JobQueue queue([&] { return ids.at(next++); });
  EXPECT_EQ(queue.submit("a", "1").id, "x");
  EXPECT_EQ(queue.submit("b", "2").id, "y");
  EXPECT_EQ(queue.get("x")->payload, "1");
  EXPECT_EQ(queue.claim({"a", "b"})->id, "x");
  EXPECT_EQ(queue.claim({"a", "b"})->id, "y");
  EXPECT_FALSE(queue.claim({"a", "b"}));
}

TEST(JobQueueTest, SubmitOutOfMemoryChangesNothing) {
  const std::string type = long_text("type");
  const std::string payload = long_text("payload");
  // Vary the number of earlier jobs so that some submissions make the hash tables grow, and
  // their type so that the submission sometimes needs a new per-type queue.
  for (const auto& earlier_type : {type, long_text("other")}) {
    for (int earlier = 0; earlier < 15; ++earlier) {
      SCOPED_TRACE(earlier);
      fail_each_allocation([&](int allowed) {
        int next_id = 0;
        JobQueue queue([&] { return long_text(std::to_string(next_id++)); });
        std::vector<std::string> expected;
        for (int i = 0; i < earlier; ++i) expected.push_back(queue.submit(earlier_type, "1").id);

        const bool succeeded =
            succeeds_with_allocations(allowed, [&] { queue.submit(type, payload); });
        const std::string id = long_text(std::to_string(earlier));
        EXPECT_EQ(queue.get(id).has_value(), succeeded);
        if (succeeded) expected.push_back(id);

        // The queue must still work, and contain exactly the expected jobs.
        expected.push_back(queue.submit(type, payload).id);
        for (const auto& expected_id : expected) {
          const auto job = queue.claim({type, earlier_type});
          EXPECT_TRUE(job && job->id == expected_id);
        }
        EXPECT_FALSE(queue.claim({type, earlier_type}));
        return succeeded;
      });
    }
  }
}

TEST(JobQueueTest, ClaimOutOfMemoryChangesNothing) {
  const std::vector<std::string> types = {long_text("type")};
  // With one job, claiming it also removes the per-type queue.
  for (int count = 1; count <= 2; ++count) {
    SCOPED_TRACE(count);
    fail_each_allocation([&](int allowed) {
      JobQueue queue;
      std::vector<Job> jobs;
      for (int i = 0; i < count; ++i) jobs.push_back(queue.submit(types[0], long_text("1")));

      const bool succeeded = succeeds_with_allocations(allowed, [&] { queue.claim(types); });
      if (!succeeded) {
        for (const auto& job : jobs) {
          expect_same_job(*queue.get(job.id), job);
          const auto claimed = queue.claim(types);
          EXPECT_TRUE(claimed && claimed->id == job.id);
        }
        EXPECT_FALSE(queue.claim(types));
      }
      return succeeded;
    });
  }
}

TEST(JobQueueTest, FinishOutOfMemoryChangesNothing) {
  const std::string value = long_text("value");
  for (const auto method : {&JobQueue::complete, &JobQueue::fail}) {
    fail_each_allocation([&](int allowed) {
      JobQueue queue;
      const std::string id = queue.submit("a", long_text("1")).id;
      const auto running = queue.claim({"a"});

      const bool succeeded =
          succeeds_with_allocations(allowed, [&] { (queue.*method)(id, value); });
      if (!succeeded) {
        expect_same_job(*queue.get(id), *running);
        const auto attempt = (queue.*method)(id, value);
        EXPECT_TRUE(attempt && attempt->finished);
      }
      return succeeded;
    });
  }
}

TEST(JobQueueTest, ConcurrentReadsSeeConsistentJobs) {
  constexpr int kWriters = 4;
  constexpr int kReaders = 4;
  constexpr int kJobsPerWriter = 500;
  // Large values take longer to copy, which makes a missing lock more likely to be noticed.
  const std::string payload(4096, 'p');
  const std::string outcome(4096, 'o');

  std::atomic<int> ids = 0;
  JobQueue queue([&ids] { return std::to_string(ids++); });
  std::atomic<int> writers_left = kWriters;
  std::latch start(kWriters + kReaders);
  std::vector<std::thread> threads;

  for (int w = 0; w < kWriters; ++w) {
    threads.emplace_back([&] {
      start.arrive_and_wait();
      for (int i = 0; i < kJobsPerWriter; ++i) {
        queue.submit("a", payload);
        // Every writer submits before it claims, so there is always a job left for it.
        const auto job = queue.claim({"a"});
        EXPECT_TRUE(job);
        if (!job) break;
        const auto attempt =
            i % 2 == 0 ? queue.complete(job->id, outcome) : queue.fail(job->id, outcome);
        EXPECT_TRUE(attempt && attempt->finished);
      }
      --writers_left;
    });
  }
  for (int r = 0; r < kReaders; ++r) {
    threads.emplace_back([&] {
      start.arrive_and_wait();
      while (writers_left > 0) {
        // The newest jobs are the ones being changed.
        const int newest = ids;
        for (int i = std::max(0, newest - kWriters); i <= newest; ++i) {
          const std::string id = std::to_string(i);
          const auto job = queue.get(id);
          if (!job) continue;
          EXPECT_EQ(job->id, id);
          EXPECT_EQ(job->type, "a");
          EXPECT_TRUE(job->payload == payload);
          EXPECT_TRUE(job->result == (job->state == JobState::kSucceeded ? outcome : ""));
          EXPECT_TRUE(job->error == (job->state == JobState::kFailed ? outcome : ""));
        }
      }
    });
  }
  for (auto& thread : threads) thread.join();

  for (int i = 0; i < kWriters * kJobsPerWriter; ++i) {
    const auto job = queue.get(std::to_string(i));
    ASSERT_TRUE(job);
    EXPECT_TRUE(job->state == JobState::kSucceeded || job->state == JobState::kFailed);
  }
}

}  // namespace
}  // namespace taskq
