#include "http/routes.hpp"

#include <nlohmann/json.hpp>

namespace taskq {

void register_routes(httplib::Server& server) {
  server.Get("/healthz", [](const httplib::Request&, httplib::Response& res) {
    res.set_content(nlohmann::json{{"status", "ok"}}.dump(), "application/json");
  });
}

}  // namespace taskq
