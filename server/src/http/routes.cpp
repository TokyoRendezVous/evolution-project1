#include "http/routes.hpp"

#include <algorithm>
#include <cstddef>
#include <nlohmann/json.hpp>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace taskq {
namespace {

using nlohmann::json;

constexpr std::size_t kMaxBodyBytes = 1048576;
constexpr int kMaxNesting = 100;
constexpr std::size_t kMaxTypeLength = 64;
constexpr char kJsonContentType[] = "application/json";

// Thrown by request handling and turned into an error response by post_json().
struct ApiError {
  int status;
  std::string_view code;
  std::string message;
};

ApiError invalid_json() { return {400, "invalid_json", "request body is not valid JSON"}; }

ApiError invalid_request(std::string message) {
  return {400, "invalid_request", std::move(message)};
}

ApiError job_not_found() { return {404, "job_not_found", "job not found"}; }

void send_error(httplib::Response& res, const ApiError& error) {
  res.status = error.status;
  res.set_content(json{{"code", error.code}, {"message", error.message}}.dump(), kJsonContentType);
}

// The payload and result are already serialized JSON, so they are inserted as they are.
void send_job(httplib::Response& res, int status, const Job& job) {
  std::string body = R"({"id":)" + json(job.id).dump();
  body += R"(,"type":)" + json(job.type).dump();
  body += R"(,"state":)" + json(to_string(job.state)).dump();
  body += R"(,"payload":)" + job.payload;
  if (job.state == JobState::kSucceeded) body += R"(,"result":)" + job.result;
  if (job.state == JobState::kFailed) body += R"(,"error":)" + json(job.error).dump();
  body += '}';
  // Always set explicitly: otherwise httplib answers a Range request with 206.
  res.status = status;
  res.set_content(std::move(body), kJsonContentType);
}

json parse_body(const std::string& body) {
  // The parser takes a NUL after a complete value as the end of the input.
  if (body.find('\0') != std::string::npos) throw invalid_json();

  // Parsing is iterative but dump() is recursive, so deep nesting must not get past this point.
  bool too_deep = false;
  const auto check_nesting = [&too_deep](int depth, json::parse_event_t event, const json&) {
    const bool opens =
        event == json::parse_event_t::object_start || event == json::parse_event_t::array_start;
    if (opens && depth >= kMaxNesting) too_deep = true;
    return !too_deep;
  };
  json value = json::parse(body, check_nesting, /*allow_exceptions=*/false);
  if (too_deep || value.is_discarded()) throw invalid_json();
  return value;
}

const json& require_field(const json& body, const std::string& name) {
  if (!body.is_object()) throw invalid_request("request body must be an object");
  const auto it = body.find(name);
  if (it == body.end()) throw invalid_request("missing required field: " + name);
  return *it;
}

bool is_type_char(char c) {
  return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '.' ||
         c == '_' || c == '-';
}

std::string to_job_type(const json& value) {
  const auto* type = value.get_ptr<const std::string*>();
  if (type == nullptr || type->empty() || type->size() > kMaxTypeLength ||
      !std::all_of(type->begin(), type->end(), is_type_char)) {
    throw invalid_request("a job type must be a string of 1 to 64 characters from A-Za-z0-9._-");
  }
  return *type;
}

std::vector<std::string> to_job_types(const json& value) {
  if (!value.is_array() || value.empty()) throw invalid_request("types must be a non-empty array");
  std::vector<std::string> types;
  types.reserve(value.size());
  for (const auto& item : value) types.push_back(to_job_type(item));
  return types;
}

void send_finish_attempt(httplib::Response& res, const std::optional<FinishAttempt>& attempt) {
  if (!attempt) throw job_not_found();
  if (!attempt->finished) {
    throw ApiError{409, "invalid_state",
                   "job is " + std::string(to_string(attempt->job.state)) + ", expected running"};
  }
  send_job(res, 200, attempt->job);
}

// Registers a POST route whose handler receives the parsed body and may throw ApiError.
template <typename Handler>
void post_json(httplib::Server& server, const std::string& pattern, Handler handler) {
  server.Post(pattern, [handler](const httplib::Request& req, httplib::Response& res) {
    try {
      handler(req, parse_body(req.body), res);
    } catch (const ApiError& error) {
      send_error(res, error);
    }
  });
}

}  // namespace

void register_routes(httplib::Server& server, JobQueue& queue) {
  server.set_payload_max_length(kMaxBodyBytes);

  // Also called for errors sent by the handlers below, which already have a body.
  server.set_error_handler([](const httplib::Request&, httplib::Response& res) {
    if (!res.body.empty()) return;
    if (res.status == 404) {
      send_error(res, {404, "route_not_found", "no such route"});
    } else if (res.status == 413) {
      send_error(res, {413, "payload_too_large",
                       "request body exceeds " + std::to_string(kMaxBodyBytes) + " bytes"});
    }
  });

  server.Get("/healthz", [](const httplib::Request&, httplib::Response& res) {
    res.status = 200;
    res.set_content(json{{"status", "ok"}}.dump(), kJsonContentType);
  });

  post_json(server, "/v1/jobs",
            [&queue](const httplib::Request&, const json& body, httplib::Response& res) {
              std::string type = to_job_type(require_field(body, "type"));
              std::string payload = require_field(body, "payload").dump();
              send_job(res, 201, queue.submit(std::move(type), std::move(payload)));
            });

  server.Get("/v1/jobs/:id", [&queue](const httplib::Request& req, httplib::Response& res) {
    if (const auto job = queue.get(req.path_params.at("id"))) {
      send_job(res, 200, *job);
    } else {
      send_error(res, job_not_found());
    }
  });

  post_json(server, "/v1/jobs/claim",
            [&queue](const httplib::Request&, const json& body, httplib::Response& res) {
              if (const auto job = queue.claim(to_job_types(require_field(body, "types")))) {
                send_job(res, 200, *job);
              } else {
                res.status = 204;
              }
            });

  post_json(server, "/v1/jobs/:id/complete",
            [&queue](const httplib::Request& req, const json& body, httplib::Response& res) {
              std::string result = require_field(body, "result").dump();
              send_finish_attempt(res, queue.complete(req.path_params.at("id"), std::move(result)));
            });

  post_json(server, "/v1/jobs/:id/fail",
            [&queue](const httplib::Request& req, const json& body, httplib::Response& res) {
              const auto* error = require_field(body, "error").get_ptr<const std::string*>();
              if (error == nullptr) throw invalid_request("error must be a string");
              send_finish_attempt(res, queue.fail(req.path_params.at("id"), *error));
            });
}

}  // namespace taskq
