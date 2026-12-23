#include <charconv>
#include <iostream>
#include <string>
#include <string_view>

#include "core/job_queue.hpp"
#include "http/routes.hpp"

namespace {

int usage() {
  std::cerr << "usage: taskq-server [--host HOST] [--port PORT]\n";
  return 2;
}

}  // namespace

int main(int argc, char** argv) {
  // There is no authentication yet, so only listen on loopback by default.
  std::string host = "127.0.0.1";
  int port = 8080;

  for (int i = 1; i < argc; i += 2) {
    const std::string_view flag = argv[i];
    if (i + 1 >= argc) return usage();
    const std::string_view value = argv[i + 1];
    if (flag == "--host") {
      host = value;
    } else if (flag == "--port") {
      const auto* end = value.data() + value.size();
      const auto [ptr, ec] = std::from_chars(value.data(), end, port);
      if (ec != std::errc{} || ptr != end || port < 1 || port > 65535) return usage();
    } else {
      return usage();
    }
  }

  taskq::JobQueue queue;
  httplib::Server server;
  taskq::register_routes(server, queue);

  if (!server.bind_to_port(host, port)) {
    std::cerr << "failed to bind " << host << ":" << port << "\n";
    return 1;
  }
  std::cout << "listening on " << host << ":" << port << std::endl;
  return server.listen_after_bind() ? 0 : 1;
}
