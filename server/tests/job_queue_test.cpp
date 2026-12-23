#include "core/job_queue.hpp"

#include <gtest/gtest.h>

#include <atomic>
#include <latch>
#include <map>
#include <set>
#include <string>
#include <thread>
#include <vector>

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

}  // namespace
}  // namespace taskq
