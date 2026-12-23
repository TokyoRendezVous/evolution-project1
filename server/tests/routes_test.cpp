#include "http/routes.hpp"

#include <gtest/gtest.h>

#include <cstdint>
#include <latch>
#include <limits>
#include <nlohmann/json.hpp>
#include <set>
#include <string>
#include <thread>
#include <vector>

#include "core/job_queue.hpp"

namespace taskq {
namespace {

using namespace std::string_literals;
using nlohmann::json;

constexpr std::size_t kMaxBodyBytes = 1048576;
const std::string kUnknownId(32, '0');

std::string nested_arrays(int levels) {
  return std::string(levels, '[') + std::string(levels, ']');
}

// A valid submission of exactly the given size.
std::string submission_of_size(std::size_t size) {
  const std::string head = R"({"type":"a","payload":")";
  const std::string tail = R"("})";
  return head + std::string(size - head.size() - tail.size(), 'x') + tail;
}

class RoutesTest : public ::testing::Test {
 protected:
  void SetUp() override {
    register_routes(server_, queue_);
    port_ = server_.bind_to_any_port("127.0.0.1");
    ASSERT_GT(port_, 0);
    thread_ = std::thread([this] { server_.listen_after_bind(); });
    server_.wait_until_ready();
  }

  void TearDown() override {
    server_.stop();
    if (thread_.joinable()) thread_.join();
  }

  httplib::Client client() const { return httplib::Client("127.0.0.1", port_); }

  httplib::Result get(const std::string& path) const { return client().Get(path); }

  httplib::Result post(const std::string& path, const std::string& body) const {
    return client().Post(path, body, "application/json");
  }

  // Checks the status and content type, and returns the parsed body.
  static json expect_json(const httplib::Result& res, int status) {
    if (!res) {
      ADD_FAILURE() << "no response: " << httplib::to_string(res.error());
      return nullptr;
    }
    EXPECT_EQ(res->status, status) << res->body;
    EXPECT_EQ(res->get_header_value("Content-Type"), "application/json");
    json body = json::parse(res->body, nullptr, /*allow_exceptions=*/false);
    EXPECT_FALSE(body.is_discarded()) << res->body;
    return body;
  }

  static void expect_error(const httplib::Result& res, int status, const std::string& code) {
    const json body = expect_json(res, status);
    ASSERT_TRUE(body.is_object());
    EXPECT_EQ(body.value("code", ""), code);
    EXPECT_NE(body.value("message", ""), "");
  }

  std::string submit(const std::string& type = "a") const {
    const json job =
        expect_json(post("/v1/jobs", json{{"type", type}, {"payload", 1}}.dump()), 201);
    return job.value("id", "");
  }

  std::string submit_and_claim() const {
    const std::string id = submit();
    EXPECT_EQ(expect_json(post("/v1/jobs/claim", R"({"types":["a"]})"), 200)["id"], id);
    return id;
  }

  json fetch(const std::string& id) const { return expect_json(get("/v1/jobs/" + id), 200); }

  // Submits a payload given as JSON text and returns the payload of the response.
  json echo(const std::string& payload) const {
    return expect_json(post("/v1/jobs", R"({"type":"a","payload":)" + payload + "}"),
                       201)["payload"];
  }

  JobQueue queue_;

 private:
  httplib::Server server_;
  std::thread thread_;
  int port_ = 0;
};

TEST_F(RoutesTest, HealthzReportsOk) {
  EXPECT_EQ(expect_json(get("/healthz"), 200), (json{{"status", "ok"}}));
}

TEST_F(RoutesTest, SubmitReturnsQueuedJob) {
  json job = expect_json(post("/v1/jobs", R"({"type":"email.send","payload":{"to":"x"}})"), 201);
  const std::string id = job.value("id", "");
  EXPECT_EQ(id.size(), 32u);
  EXPECT_EQ(id.find_first_not_of("0123456789abcdef"), std::string::npos);
  // Comparing whole objects also checks that result and error are absent.
  EXPECT_EQ(
      job,
      (json{{"id", id}, {"type", "email.send"}, {"state", "queued"}, {"payload", {{"to", "x"}}}}));
  EXPECT_EQ(fetch(id), job);
}

TEST_F(RoutesTest, CompletedJobHasResultOnly) {
  const std::string id = submit();
  json expected = {{"id", id}, {"type", "a"}, {"state", "running"}, {"payload", 1}};
  EXPECT_EQ(expect_json(post("/v1/jobs/claim", R"({"types":["a"]})"), 200), expected);
  EXPECT_EQ(fetch(id), expected);

  expected["state"] = "succeeded";
  expected["result"] = {{"n", 42}};
  EXPECT_EQ(expect_json(post("/v1/jobs/" + id + "/complete", R"({"result":{"n":42}})"), 200),
            expected);
  EXPECT_EQ(fetch(id), expected);
}

TEST_F(RoutesTest, FailedJobHasErrorOnly) {
  const std::string error = "quote \" backslash \\ newline \n nul \0 \u4e2d"s;
  for (const auto& message : {error, ""s}) {
    const std::string id = submit_and_claim();
    const json expected = {
        {"id", id}, {"type", "a"}, {"state", "failed"}, {"payload", 1}, {"error", message}};
    EXPECT_EQ(expect_json(post("/v1/jobs/" + id + "/fail", json{{"error", message}}.dump()), 200),
              expected);
    EXPECT_EQ(fetch(id), expected);
  }
}

TEST_F(RoutesTest, NullPayloadAndResultArePresent) {
  const json submitted = expect_json(post("/v1/jobs", R"({"type":"a","payload":null})"), 201);
  ASSERT_TRUE(submitted.contains("payload"));
  EXPECT_TRUE(submitted["payload"].is_null());
  EXPECT_FALSE(submitted.contains("result"));
  EXPECT_FALSE(submitted.contains("error"));

  const std::string id = submitted.value("id", "");
  expect_json(post("/v1/jobs/claim", R"({"types":["a"]})"), 200);
  expect_json(post("/v1/jobs/" + id + "/complete", R"({"result":null})"), 200);
  const json job = fetch(id);
  ASSERT_TRUE(job.contains("result"));
  EXPECT_TRUE(job["result"].is_null());
  EXPECT_TRUE(job.contains("payload"));
  EXPECT_FALSE(job.contains("error"));
}

TEST_F(RoutesTest, ClaimFollowsOrderAndTypes) {
  const std::string first = submit("a");
  const std::string second = submit("b");
  const std::string third = submit("a");
  EXPECT_EQ(expect_json(post("/v1/jobs/claim", R"({"types":["b","none"]})"), 200)["id"], second);
  EXPECT_EQ(expect_json(post("/v1/jobs/claim", R"({"types":["b","a","a"]})"), 200)["id"], first);
  EXPECT_EQ(expect_json(post("/v1/jobs/claim", R"({"types":["b","a"]})"), 200)["id"], third);

  const auto res = post("/v1/jobs/claim", R"({"types":["a","b"]})");
  ASSERT_TRUE(res);
  EXPECT_EQ(res->status, 204);
  EXPECT_EQ(res->body, "");
}

TEST_F(RoutesTest, ConcurrentClaimsReturnEachJobOnce) {
  constexpr int kWorkers = 8;
  constexpr int kJobs = 100;
  for (int i = 0; i < kJobs; ++i) queue_.submit("a", "1");

  std::vector<std::vector<std::string>> claimed(kWorkers);
  std::latch start(kWorkers);
  std::vector<std::thread> threads;
  for (int w = 0; w < kWorkers; ++w) {
    threads.emplace_back([&, w] {
      auto connection = client();
      start.arrive_and_wait();
      while (true) {
        const auto res =
            connection.Post("/v1/jobs/claim", R"({"types":["a"]})", "application/json");
        if (!res || res->status != 200) {
          EXPECT_TRUE(res && res->status == 204);
          return;
        }
        claimed[w].push_back(json::parse(res->body)["id"]);
      }
    });
  }
  for (auto& thread : threads) thread.join();

  std::set<std::string> unique;
  std::size_t total = 0;
  for (const auto& ids : claimed) {
    total += ids.size();
    unique.insert(ids.begin(), ids.end());
  }
  EXPECT_EQ(total, static_cast<std::size_t>(kJobs));
  EXPECT_EQ(unique.size(), static_cast<std::size_t>(kJobs));
}

TEST_F(RoutesTest, UnknownFieldsAndQueryParametersAreIgnored) {
  const json job = expect_json(
      post("/v1/jobs?x=1", R"({"type":"a","payload":1,"id":"mine","state":"failed","x":2})"), 201);
  const std::string id = job.value("id", "");
  EXPECT_NE(id, "mine");
  EXPECT_EQ(job, (json{{"id", id}, {"type", "a"}, {"state", "queued"}, {"payload", 1}}));

  EXPECT_EQ(expect_json(post("/v1/jobs/claim?x=1", R"({"types":["a"],"x":1})"), 200)["id"], id);
  const json done =
      expect_json(post("/v1/jobs/" + id + "/complete?x=1", R"({"result":1,"error":"x"})"), 200);
  EXPECT_FALSE(done.contains("error"));
  EXPECT_EQ(expect_json(get("/v1/jobs/" + id + "?x=1"), 200), done);
}

TEST_F(RoutesTest, UnmatchedRouteIsNotFound) {
  for (const auto* path : {"/", "/nope", "/v1/jobs", "/v1/jobs/a/complete", "/v1/jobs/a/b/c"}) {
    SCOPED_TRACE(path);
    expect_error(get(path), 404, "route_not_found");
  }
  // The path exists for another method in some of these: still 404, not 405.
  for (const auto* path : {"/", "/healthz", "/v1/jobs/a", "/v1/jobs/a/retry"}) {
    SCOPED_TRACE(path);
    expect_error(post(path, "{}"), 404, "route_not_found");
  }
}

TEST_F(RoutesTest, UnknownJobIsNotFound) {
  submit();
  // None of these is a 400, even though most are not in the id format.
  for (const auto& id : {kUnknownId, "claim"s, "x"s, "%20"s, "%00"s, "%0A"s, "%FF"s, "a%3Fb"s,
                         "%E4%B8%AD"s, std::string(1000, 'f')}) {
    SCOPED_TRACE(id);
    expect_error(get("/v1/jobs/" + id), 404, "job_not_found");
    expect_error(post("/v1/jobs/" + id + "/complete", R"({"result":1})"), 404, "job_not_found");
    expect_error(post("/v1/jobs/" + id + "/fail", R"({"error":""})"), 404, "job_not_found");
  }
}

TEST_F(RoutesTest, FinishingJobThatIsNotRunningIsInvalidState) {
  const auto expect_rejected = [this](const std::string& id) {
    const json before = fetch(id);
    expect_error(post("/v1/jobs/" + id + "/complete", R"({"result":"new"})"), 409, "invalid_state");
    expect_error(post("/v1/jobs/" + id + "/fail", R"({"error":"new"})"), 409, "invalid_state");
    EXPECT_EQ(fetch(id), before);
  };

  const std::string succeeded = submit_and_claim();
  expect_json(post("/v1/jobs/" + succeeded + "/complete", R"({"result":1})"), 200);
  expect_rejected(succeeded);

  const std::string failed = submit_and_claim();
  expect_json(post("/v1/jobs/" + failed + "/fail", R"({"error":"x"})"), 200);
  expect_rejected(failed);

  const std::string queued = submit();
  expect_rejected(queued);
  EXPECT_EQ(expect_json(post("/v1/jobs/claim", R"({"types":["a"]})"), 200)["id"], queued);
}

TEST_F(RoutesTest, UnparsableBodyIsInvalidJson) {
  const std::string running = submit_and_claim();
  const std::string queued = submit();

  // Each value is placed where any JSON value is allowed, so only parsing can reject it.
  const std::vector<std::string> bad_values = {"",
                                               "nul",
                                               "'x'",
                                               "01",
                                               "NaN",
                                               "1e400",
                                               "-1e400",
                                               "[1,]",
                                               "// c\n1",
                                               "\"\xff\"",
                                               "\"\xc0\x80\"",
                                               "\"\xed\xa0\x80\"",
                                               "\"\\ud800\"",
                                               "\"\\udc00\"",
                                               "\"\\ud800\\u0041\"",
                                               "\"a\nb\"",
                                               "\"a\0b\""s,
                                               std::string(400, '9'),
                                               nested_arrays(100),
                                               "[[1]"};
  for (const auto& path : {"/v1/jobs"s, "/v1/jobs/claim"s, "/v1/jobs/" + running + "/complete",
                           "/v1/jobs/" + running + "/fail"}) {
    SCOPED_TRACE(path);
    for (const auto& value : bad_values) {
      SCOPED_TRACE(value);
      expect_error(
          post(path, R"({"type":"a","types":["a"],"result":1,"error":"","payload":)" + value + "}"),
          400, "invalid_json");
    }
    const std::string valid = R"({"type":"a","types":["a"],"result":1,"error":"","payload":1})";
    for (const auto& body :
         {""s, " "s, "{"s, valid + "x", valid + valid, "\0"s + valid, valid + "\0"s,
          valid + "\0garbage"s, std::string(kMaxBodyBytes, '[')}) {
      SCOPED_TRACE(body.substr(0, 100));
      expect_error(post(path, body), 400, "invalid_json");
    }
  }

  EXPECT_EQ(fetch(running)["state"], "running");
  EXPECT_EQ(queue_.claim({"a"})->id, queued);
  EXPECT_FALSE(queue_.claim({"a"}));
}

TEST_F(RoutesTest, BodyBreakingTheSchemaIsInvalidRequest) {
  const std::string running = submit_and_claim();
  const std::string queued = submit();
  const auto expect_rejected = [this](const std::string& path,
                                      const std::vector<std::string>& bodies) {
    SCOPED_TRACE(path);
    std::vector<std::string> all = {"null", "[]", "1", "\"x\"", "true", "{}"};
    all.insert(all.end(), bodies.begin(), bodies.end());
    for (const auto& body : all) {
      SCOPED_TRACE(body);
      expect_error(post(path, body), 400, "invalid_request");
    }
  };

  const std::vector<std::string> bad_types = {
      "null",         "1",          "true",
      "[]",           "{}",         "\"\"",
      "\"a b\"",      "\"a/b\"",    "\"a\\n\"",
      "\"a\\u0000\"", "\"\u00e9\"", json(std::string(65, 'a')).dump()};
  std::vector<std::string> submissions = {R"({"type":"a"})", R"({"payload":1})",
                                          R"({"Type":"a","payload":1})"};
  std::vector<std::string> claims = {R"({"types":null})", R"({"types":"a"})", R"({"types":{}})",
                                     R"({"types":{"a":"a"}})", R"({"types":[]})"};
  for (const auto& type : bad_types) {
    submissions.push_back(R"({"payload":1,"type":)" + type + "}");
    claims.push_back(R"({"types":["a",)" + type + "]}");
  }
  expect_rejected("/v1/jobs", submissions);
  expect_rejected("/v1/jobs/claim", claims);
  expect_rejected("/v1/jobs/" + running + "/complete", {R"({"error":"x"})"});
  expect_rejected("/v1/jobs/" + running + "/fail",
                  {R"({"result":1})", R"({"error":null})", R"({"error":1})", R"({"error":["x"]})"});

  EXPECT_EQ(fetch(running)["state"], "running");
  EXPECT_EQ(queue_.claim({"a"})->id, queued);
  EXPECT_FALSE(queue_.claim({"a"}));
}

TEST_F(RoutesTest, TypeConstraintBoundaries) {
  for (const auto& type : {"A"s, "azAZ09._-"s, std::string(64, 'a')}) {
    const std::string id = submit(type);
    EXPECT_EQ(fetch(id)["type"], type);
    EXPECT_EQ(expect_json(post("/v1/jobs/claim", json{{"types", {type}}}.dump()), 200)["id"], id);
  }
}

TEST_F(RoutesTest, BodySizeLimit) {
  const json job = expect_json(post("/v1/jobs", submission_of_size(kMaxBodyBytes)), 201);
  EXPECT_EQ(fetch(job.value("id", "")), job);
  ASSERT_TRUE(queue_.claim({"a"}));

  const std::string running = submit_and_claim();
  for (const auto& path : {"/v1/jobs"s, "/v1/jobs/claim"s, "/v1/jobs/" + running + "/complete",
                           "/v1/jobs/" + running + "/fail"}) {
    SCOPED_TRACE(path);
    expect_error(post(path, submission_of_size(kMaxBodyBytes + 1)), 413, "payload_too_large");
  }
  EXPECT_EQ(fetch(running)["state"], "running");
  EXPECT_FALSE(queue_.claim({"a"}));
}

TEST_F(RoutesTest, BodySizeLimitAppliesToChunkedBodies) {
  const auto post_chunked = [this](const std::string& body) {
    return client().Post(
        "/v1/jobs",
        [&body](std::size_t, httplib::DataSink& sink) {
          sink.write(body.data(), body.size());
          sink.done();
          return true;
        },
        "application/json");
  };
  expect_json(post_chunked(submission_of_size(kMaxBodyBytes)), 201);
  ASSERT_TRUE(queue_.claim({"a"}));
  expect_error(post_chunked(submission_of_size(kMaxBodyBytes + 1)), 413, "payload_too_large");
  EXPECT_FALSE(queue_.claim({"a"}));
}

TEST_F(RoutesTest, NestingLimit) {
  // The request object is level 1, so the payload may use the other 99.
  EXPECT_EQ(echo(nested_arrays(99)), json::parse(nested_arrays(99)));
  expect_error(post("/v1/jobs", R"({"type":"a","payload":)" + nested_arrays(100) + "}"), 400,
               "invalid_json");

  // The limit is on depth, not on the number of arrays.
  std::string siblings = "[[]";
  for (int i = 0; i < 200; ++i) siblings += ",[]";
  EXPECT_EQ(echo(siblings + "]").size(), 201u);

  // Bodies that are not objects: 100 levels parse and fail the schema, 101 do not parse.
  expect_error(post("/v1/jobs", nested_arrays(100)), 400, "invalid_request");
  expect_error(post("/v1/jobs", nested_arrays(101)), 400, "invalid_json");

  std::string objects = "1";
  for (int i = 0; i < 99; ++i) objects = R"({"k":)" + objects + "}";
  EXPECT_EQ(echo(objects), json::parse(objects));
  expect_error(post("/v1/jobs", R"({"type":"a","payload":{"k":)" + objects + "}}"), 400,
               "invalid_json");
}

TEST_F(RoutesTest, JsonValuesArePreserved) {
  EXPECT_EQ(echo("-9223372036854775808").get<std::int64_t>(),
            std::numeric_limits<std::int64_t>::min());
  EXPECT_EQ(echo("18446744073709551615").get<std::uint64_t>(),
            std::numeric_limits<std::uint64_t>::max());
  EXPECT_EQ(echo("18446744073709551616").get<double>(), 18446744073709551616.0);
  EXPECT_EQ(echo("0.1").get<double>(), 0.1);
  EXPECT_EQ(echo("1.7976931348623157e308").get<double>(), std::numeric_limits<double>::max());
  EXPECT_EQ(echo(R"("\u0000\ud83d\ude00\"\\")").get<std::string>(), "\0\U0001F600\"\\"s);
  EXPECT_EQ(echo(R"({"a":1,"b":[true,false,null,""],"a":{"c":2}})"),
            json::parse(R"({"a":{"c":2},"b":[true,false,null,""]})"));

  const json job =
      expect_json(post("/v1/jobs", R"({"type":1,"type":"b","payload":1,"payload":2})"), 201);
  EXPECT_EQ(job["type"], "b");
  EXPECT_EQ(job["payload"], 2);
}

TEST_F(RoutesTest, FirstFailedCheckDecidesTheResponse) {
  const std::string queued = submit();
  const std::string too_large(kMaxBodyBytes + 1, 'x');
  expect_error(post("/v1/nope", too_large), 404, "route_not_found");
  expect_error(post("/v1/nope", "{"), 404, "route_not_found");

  for (const auto& id : {kUnknownId, queued}) {
    for (const auto* action : {"/complete", "/fail"}) {
      const std::string path = "/v1/jobs/" + id + action;
      SCOPED_TRACE(path);
      expect_error(post(path, too_large), 413, "payload_too_large");
      expect_error(post(path, "[] x"), 400, "invalid_json");
      expect_error(post(path, "{}"), 400, "invalid_request");
    }
  }
  expect_error(post("/v1/jobs/" + kUnknownId + "/complete", R"({"result":1})"), 404,
               "job_not_found");
  expect_error(post("/v1/jobs/" + queued + "/complete", R"({"result":1})"), 409, "invalid_state");
}

TEST_F(RoutesTest, RangeHeaderIsIgnored) {
  const std::string id = submit();
  for (const auto& path : {"/healthz"s, "/v1/jobs/" + id}) {
    const auto res = client().Get(path, httplib::Headers{{"Range", "bytes=0-1"}});
    EXPECT_EQ(expect_json(res, 200), expect_json(get(path), 200));
  }
}

}  // namespace
}  // namespace taskq
