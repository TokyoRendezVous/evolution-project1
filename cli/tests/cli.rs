//! Runs the real binary against a fake server and checks the bytes on the wire.

use std::io::{ErrorKind, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::process::{Command, Output, Stdio};
use std::sync::mpsc::{self, Receiver};
use std::thread;
use std::time::Duration;

const JOB: &str = r#"{"id":"3f2b","type":"email.send","state":"queued","payload":null}"#;

const MAYBE_CREATED: &str = "the job may still have been created";

struct Request {
    line: String,
    headers: String,
    body: String,
}

/// Answers a single connection with a canned response.
struct FakeServer {
    url: String,
    request: Receiver<(Request, TcpListener)>,
}

impl FakeServer {
    fn start(status: &str, body: impl Into<Vec<u8>>) -> Self {
        let body = body.into();
        let mut response = format!(
            "HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
            body.len()
        )
        .into_bytes();
        response.extend(body);
        Self::start_raw(response)
    }

    fn start_raw(response: Vec<u8>) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        let (sender, request) = mpsc::channel();
        thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let request = read_request(&mut stream);
            stream.write_all(&response).unwrap();
            drop(stream);
            sender.send((request, listener)).unwrap();
        });
        Self { url, request }
    }

    /// Returns the request, after checking that it was the only one.
    /// Call this after the CLI has exited.
    fn only_request(self) -> Request {
        let (request, listener) = self
            .request
            .recv_timeout(Duration::from_secs(5))
            .expect("the CLI sent no request");
        assert_no_connection(&listener);
        request
    }
}

fn read_request(stream: &mut TcpStream) -> Request {
    let mut head = Vec::new();
    let mut byte = [0];
    while !head.ends_with(b"\r\n\r\n") {
        stream.read_exact(&mut byte).unwrap();
        head.push(byte[0]);
    }
    let head = String::from_utf8(head).unwrap();
    let (line, headers) = head.split_once("\r\n").unwrap();
    let headers = headers.to_ascii_lowercase();
    let length = headers
        .lines()
        .find_map(|header| header.strip_prefix("content-length: "))
        .map_or(0, |length| length.parse().unwrap());
    let mut body = vec![0; length];
    stream.read_exact(&mut body).unwrap();
    Request {
        line: line.to_owned(),
        headers,
        body: String::from_utf8(body).unwrap(),
    }
}

/// The OS queues connections, so one made earlier would still be waiting here.
fn assert_no_connection(listener: &TcpListener) {
    listener.set_nonblocking(true).unwrap();
    let err = listener.accept().expect_err("unexpected connection");
    assert_eq!(err.kind(), ErrorKind::WouldBlock);
}

fn command(server: &str, args: &[&str]) -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_taskq"));
    // Proxy variables from the developer's shell must not affect the tests.
    command.env_clear().args(["--server", server]).args(args);
    command
}

fn taskq(server: &str, args: &[&str]) -> Output {
    command(server, args).output().unwrap()
}

#[track_caller]
fn assert_success(output: &Output, stdout: &str) {
    assert_eq!(String::from_utf8_lossy(&output.stderr), "");
    assert_eq!(String::from_utf8_lossy(&output.stdout), stdout);
    assert_eq!(output.status.code(), Some(0));
}

/// Checks the exit code and that stdout is empty, then returns stderr.
#[track_caller]
fn assert_failure(output: &Output) -> String {
    assert_eq!(String::from_utf8_lossy(&output.stdout), "");
    assert_eq!(output.status.code(), Some(1));
    String::from_utf8(output.stderr.clone()).unwrap()
}

/// Runs a command that must fail without contacting the server, and returns stderr.
#[track_caller]
fn rejected_before_request(args: &[&str]) -> String {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let stderr = assert_failure(&taskq(&url, args));
    assert_no_connection(&listener);
    stderr
}

#[test]
fn submit_sends_the_job_and_prints_the_response() {
    let server = FakeServer::start("201 Created", JOB);
    let output = taskq(
        &server.url,
        &["submit", "email.send", "--payload", r#"{"to":"ada"}"#],
    );

    assert_success(&output, &format!("{JOB}\n"));
    let request = server.only_request();
    assert_eq!(request.line, "POST /v1/jobs HTTP/1.1");
    assert!(
        request
            .headers
            .contains("content-type: application/json\r\n")
    );
    assert_eq!(
        request.body,
        r#"{"type":"email.send","payload":{"to":"ada"}}"#
    );
}

#[test]
fn submit_escapes_the_type() {
    let server = FakeServer::start("201 Created", JOB);
    taskq(&server.url, &["submit", "a\"b\\", "--payload", "null"]);

    assert_eq!(
        server.only_request().body,
        r#"{"type":"a\"b\\","payload":null}"#
    );
}

#[test]
fn payload_is_sent_and_printed_unchanged() {
    for payload in [
        "0.9288204353620411",
        "18446744073709551616",
        "1.0",
        "1e2",
        "-1",
        "null",
        r#""\u00e9é""#,
        r#"{"b": 0.9288204353620411, "a": [1, 1.50]}"#,
    ] {
        let job = format!(r#"{{"id":"3f2b","payload":{payload}}}"#);

        let server = FakeServer::start("201 Created", job.as_str());
        let output = taskq(&server.url, &["submit", "t", "--payload", payload]);
        assert_success(&output, &format!("{job}\n"));
        assert_eq!(
            server.only_request().body,
            format!(r#"{{"type":"t","payload":{payload}}}"#)
        );

        let server = FakeServer::start("200 OK", job.as_str());
        let output = taskq(&server.url, &["get", "3f2b"]);
        assert_success(&output, &format!("{job}\n"));
    }
}

#[test]
fn large_responses_are_accepted() {
    let job = format!(r#"{{"payload":"{}"}}"#, "x".repeat(8_000_000));
    let server = FakeServer::start("200 OK", job.as_str());
    let output = taskq(&server.url, &["get", "abc"]);
    assert_eq!(String::from_utf8_lossy(&output.stderr), "");
    // Not assert_eq, which would print megabytes on failure.
    assert!(output.stdout == format!("{job}\n").into_bytes());
}

#[test]
fn submit_rejects_invalid_json_before_sending() {
    for payload in ["", "{", "{'a': 1}", "hello", "1 2", "NaN", "\"\n\""] {
        let stderr = rejected_before_request(&["submit", "t", "--payload", payload]);
        assert!(
            stderr.starts_with("error: failed to submit job: invalid --payload: not valid JSON: "),
            "{payload:?}: {stderr}"
        );
    }
}

#[test]
fn get_requests_the_job_and_prints_the_response() {
    let server = FakeServer::start("200 OK", format!("{JOB}\n"));
    let output = taskq(&format!("{}/", server.url), &["get", "3f2b"]);

    assert_success(&output, &format!("{JOB}\n"));
    let request = server.only_request();
    assert_eq!(request.line, "GET /v1/jobs/3f2b HTTP/1.1");
    assert_eq!(request.body, "");
}

#[test]
fn get_encodes_the_id_as_one_path_segment() {
    for (id, segment) in [
        ("a%2Fb", "a%252Fb"),
        ("a?b=c&d", "a%3Fb%3Dc%26d"),
        ("a#b", "a%23b"),
        ("a b", "a%20b"),
        ("a\\b\n", "a%5Cb%0A"),
        ("é任", "%C3%A9%E4%BB%BB"),
        ("...", "..."),
        ("Az09-._~", "Az09-._~"),
    ] {
        let server = FakeServer::start("200 OK", JOB);
        taskq(&server.url, &["get", id]);
        assert_eq!(
            server.only_request().line,
            format!("GET /v1/jobs/{segment} HTTP/1.1")
        );
    }
}

#[test]
fn get_rejects_ids_that_are_not_a_path_segment_before_sending() {
    for id in ["", ".", "..", "/", "a/b", "../healthz"] {
        let stderr = rejected_before_request(&["get", id]);
        assert!(
            stderr.starts_with(&format!("error: failed to get job: invalid job id {id:?}")),
            "{stderr}"
        );
    }
}

#[test]
fn server_errors_are_reported_on_stderr() {
    let server = FakeServer::start(
        "400 Bad Request",
        r#"{"code":"invalid_request","message":"type is too long"}"#,
    );
    let output = taskq(&server.url, &["submit", "t", "--payload", "1"]);
    assert_eq!(
        assert_failure(&output),
        "error: failed to submit job: server returned 400 Bad Request: \
         invalid_request: type is too long\n"
    );

    let server = FakeServer::start(
        "404 Not Found",
        r#"{"code":"job_not_found","message":"job not found"}"#,
    );
    let output = taskq(&server.url, &["get", "abc"]);
    assert_eq!(
        assert_failure(&output),
        "error: failed to get job: server returned 404 Not Found: job_not_found: job not found\n"
    );
}

#[test]
fn control_characters_in_server_messages_are_escaped() {
    let server = FakeServer::start(
        "400 Bad Request",
        r#"{"code":"invalid_request","message":"é任务 \"a\"\n\u001b[31mred\u009b"}"#,
    );
    let stderr = assert_failure(&taskq(&server.url, &["get", "abc"]));
    assert_eq!(
        stderr,
        "error: failed to get job: server returned 400 Bad Request: \
         invalid_request: é任务 \"a\"\\n\\u{1b}[31mred\\u{9b}\n"
    );
}

#[test]
fn errors_without_an_error_body_are_reported_and_not_retried() {
    let long = "x".repeat(1000);
    let truncated = format!("unexpected response body: \"{}\"...", "x".repeat(200));
    for (status, body, detail) in [
        ("500 Internal Server Error", "", "empty response body"),
        ("414 URI Too Long", "", "empty response body"),
        (
            "502 Bad Gateway",
            "<h1>\nBad</h1>\n",
            r#"unexpected response body: "<h1>\nBad</h1>""#,
        ),
        (
            "503 Service Unavailable",
            "[1]",
            r#"unexpected response body: "[1]""#,
        ),
        ("500 Internal Server Error", &long, &truncated),
    ] {
        for (args, action) in [
            (&["submit", "t", "--payload", "1"][..], "submit"),
            (&["get", "abc"][..], "get"),
        ] {
            let server = FakeServer::start(status, body);
            let output = taskq(&server.url, args);
            let warning = if action == "submit" && status.starts_with('5') {
                format!("{MAYBE_CREATED}: ")
            } else {
                String::new()
            };
            assert_eq!(
                assert_failure(&output),
                format!(
                    "error: failed to {action} job: {warning}server returned {status}: {detail}\n"
                )
            );
            server.only_request();
        }
    }
}

#[test]
fn redirects_are_errors() {
    let server =
        FakeServer::start_raw(b"HTTP/1.1 302 Found\r\nLocation: /healthz\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".to_vec());
    let stderr = assert_failure(&taskq(&server.url, &["submit", "t", "--payload", "1"]));
    assert!(stderr.contains("server returned 302 Found"), "{stderr}");
    server.only_request();
}

#[test]
fn success_without_a_job_is_an_error() {
    for (body, detail) in [
        (&b""[..], "200 OK with invalid JSON"),
        (b"<html>", "200 OK with invalid JSON"),
        (b"{\"a\":\"\xff\"}", "200 OK with invalid JSON"),
        (b"null", "200 OK without a job: \"null\""),
    ] {
        let server = FakeServer::start("200 OK", body);
        let stderr = assert_failure(&taskq(&server.url, &["get", "abc"]));
        assert!(
            stderr.starts_with(&format!(
                "error: failed to get job: server returned {detail}"
            )),
            "{stderr}"
        );
    }
}

#[test]
fn lost_response_is_an_error_and_not_retried() {
    for args in [&["submit", "t", "--payload", "1"][..], &["get", "abc"]] {
        let server = FakeServer::start_raw(Vec::new());
        let stderr = assert_failure(&taskq(&server.url, args));
        assert!(stderr.contains("/v1/jobs"), "{stderr}");
        assert_eq!(
            stderr.contains(MAYBE_CREATED),
            args[0] == "submit",
            "{stderr}"
        );
        server.only_request();
    }
}

#[test]
fn submit_warns_when_the_server_stops_reading_the_body() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let server = thread::spawn(move || {
        let (mut stream, _) = listener.accept().unwrap();
        stream.read_exact(&mut [0]).unwrap();
    });
    // Close to the longest single argument that Linux allows.
    let payload = format!("\"{}\"", "x".repeat(120_000));
    let stderr = assert_failure(&taskq(&url, &["submit", "t", "--payload", &payload]));
    assert!(stderr.contains(MAYBE_CREATED), "{stderr}");
    server.join().unwrap();
}

#[test]
fn submit_warns_unless_the_response_rules_out_a_created_job() {
    for (response, warns) in [
        ("201 Created\r\nContent-Length: 100\r\n\r\n{}", true),
        ("201 Created\r\nContent-Length: 0\r\n\r\n", true),
        ("201 Created\r\nContent-Length: 6\r\n\r\n<html>", true),
        ("201 Created\r\nContent-Length: 4\r\n\r\nnull", true),
        ("nonsense\r\n\r\n", true),
        ("302 Found\r\nContent-Length: 0\r\n\r\n", true),
        (
            "500 Internal Server Error\r\nContent-Length: 0\r\n\r\n",
            true,
        ),
        ("502 Bad Gateway\r\nContent-Length: 0\r\n\r\n", true),
        ("504 Gateway Timeout\r\nContent-Length: 0\r\n\r\n", true),
        ("400 Bad Request\r\nContent-Length: 0\r\n\r\n", false),
        ("413 Content Too Large\r\nContent-Length: 0\r\n\r\n", false),
    ] {
        let server = FakeServer::start_raw(format!("HTTP/1.1 {response}").into_bytes());
        let stderr = assert_failure(&taskq(&server.url, &["submit", "t", "--payload", "1"]));
        assert_eq!(
            stderr.contains(MAYBE_CREATED),
            warns,
            "{response}: {stderr}"
        );
    }
}

#[test]
fn truncated_response_is_an_error() {
    for status in ["200 OK", "500 Internal Server Error"] {
        let server = FakeServer::start_raw(
            format!("HTTP/1.1 {status}\r\nContent-Length: 100\r\n\r\n{{}}").into_bytes(),
        );
        let stderr = assert_failure(&taskq(&server.url, &["get", "abc"]));
        assert!(stderr.contains("could not read the response"), "{stderr}");
        assert_eq!(stderr.contains(status), status.starts_with('5'), "{stderr}");
    }
}

#[test]
fn unreachable_server_is_an_error() {
    // Port 1 is reserved and nothing listens on it.
    let stderr = assert_failure(&taskq("http://127.0.0.1:1", &["get", "abc"]));
    assert!(
        stderr.starts_with(
            "error: failed to get job: request to http://127.0.0.1:1/v1/jobs/abc failed: "
        ),
        "{stderr}"
    );

    // Nothing was sent, so there is no doubt about whether the job exists.
    for server in ["http://127.0.0.1:1", "ftp://127.0.0.1", "nonsense"] {
        let stderr = assert_failure(&taskq(server, &["submit", "t", "--payload", "1"]));
        assert!(stderr.contains("/v1/jobs failed: "), "{stderr}");
        assert!(!stderr.contains(MAYBE_CREATED), "{stderr}");
    }
}

#[test]
fn closed_stdout_is_an_error_not_a_panic() {
    let server = FakeServer::start("201 Created", JOB);
    let mut child = command(&server.url, &["submit", "t", "--payload", "1"]);
    let (reader, writer) = std::io::pipe().unwrap();
    drop(reader);
    let output = child
        .stdout(writer)
        .stderr(Stdio::piped())
        .spawn()
        .unwrap()
        .wait_with_output()
        .unwrap();
    let stderr = assert_failure(&output);
    assert!(
        stderr.contains("the job was created: could not write to stdout"),
        "{stderr}"
    );
}

#[test]
fn health_prints_ok_or_fails() {
    let server = FakeServer::start("200 OK", r#"{"status":"ok"}"#);
    assert_success(&taskq(&server.url, &["health"]), "ok\n");
    assert_eq!(server.only_request().line, "GET /healthz HTTP/1.1");

    let server = FakeServer::start("503 Service Unavailable", "");
    let stderr = assert_failure(&taskq(&server.url, &["health"]));
    assert!(stderr.starts_with("error: request to "), "{stderr}");
}
