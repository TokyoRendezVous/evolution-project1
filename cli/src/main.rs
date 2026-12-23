use std::io::{self, ErrorKind, Write};
use std::process::ExitCode;
use std::time::Duration;

use anyhow::{Context, Result, bail};
use clap::{Parser, Subcommand};
use serde_json::value::RawValue;
use ureq::config::ConfigBuilder;
use ureq::http::{Response, StatusCode};
use ureq::typestate::AgentScope;
use ureq::{Agent, Timeout};

/// Limit for a whole request, from connecting to reading the last byte of the response.
const REQUEST_TIMEOUT: Duration = Duration::from_secs(30);

/// Limit for looking up the server and connecting to it. Being shorter than `REQUEST_TIMEOUT`,
/// it tells apart requests that were never sent.
const CONNECT_TIMEOUT: Duration = Duration::from_secs(10);

/// Limit for a response body. `payload` and `result` can each be close to 1 MiB as submitted,
/// and together reach about 7.5 MB once the server has reformatted their numbers.
const MAX_RESPONSE_BYTES: u64 = 10 * 1024 * 1024;

/// How much of an unrecognized error body to show.
const MAX_SNIPPET_CHARS: usize = 200;

/// Command-line client for the taskq job queue.
#[derive(Parser)]
#[command(name = "taskq", version)]
struct Cli {
    /// Base URL of the taskq server.
    #[arg(long, env = "TASKQ_URL", default_value = "http://127.0.0.1:8080")]
    server: String,

    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Check that the server is up.
    Health,
    /// Submit a job and print it as JSON.
    Submit {
        /// Kind of work, for example `email.send`.
        #[arg(value_name = "TYPE")]
        job_type: String,

        /// Input for the worker; any JSON value.
        // Negative numbers are valid JSON, so a leading hyphen must be accepted.
        #[arg(long, value_name = "JSON", allow_hyphen_values = true)]
        payload: String,
    },
    /// Get a job by id and print it as JSON.
    Get { id: String },
}

fn health(server: &str) -> Result<()> {
    let url = format!("{}/healthz", server.trim_end_matches('/'));
    let body: serde_json::Value = ureq::get(&url)
        .call()
        .with_context(|| format!("request to {url} failed"))?
        .body_mut()
        .read_json()
        .context("server returned invalid JSON")?;
    if body["status"] != "ok" {
        bail!("server is unhealthy: {body}");
    }
    println!("ok");
    Ok(())
}

fn jobs_url(server: &str) -> String {
    format!("{}/v1/jobs", server.trim_end_matches('/'))
}

fn agent_config(timeout: Duration) -> ConfigBuilder<AgentScope> {
    Agent::config_builder()
        // Error responses must stay readable: their body says what went wrong.
        .http_status_as_error(false)
        // The API never redirects, and following one would turn a POST into a GET.
        .max_redirects(0)
        .timeout_resolve(Some(CONNECT_TIMEOUT))
        .timeout_connect(Some(CONNECT_TIMEOUT))
        .timeout_global(Some(timeout))
}

fn submit(agent: &Agent, server: &str, job_type: &str, payload: &str) -> Result<String> {
    let payload: &RawValue =
        serde_json::from_str(payload).context("invalid --payload: not valid JSON")?;
    let job_type = serde_json::Value::from(job_type);
    let body = format!(r#"{{"type":{job_type},"payload":{payload}}}"#);

    let url = jobs_url(server);
    let response = agent
        .post(&url)
        .content_type("application/json")
        .send(&body);
    let surely_not_created = match &response {
        // Redirects are not in the contract, so one says nothing about the job.
        Ok(response) => response.status().is_client_error(),
        Err(err) => was_never_sent(err),
    };
    let job = response
        .with_context(|| format!("request to {url} failed"))
        .and_then(read_job);
    if surely_not_created {
        job
    } else {
        job.context("the job may still have been created")
    }
}

/// Whether this error proves that the request did not reach the server.
fn was_never_sent(err: &ureq::Error) -> bool {
    match err {
        ureq::Error::BadUri(_) | ureq::Error::Http(_) | ureq::Error::HostNotFound => true,
        ureq::Error::Timeout(timeout) => matches!(timeout, Timeout::Resolve | Timeout::Connect),
        ureq::Error::Io(err) => {
            err.kind() == ErrorKind::ConnectionRefused
                // The standard library has no stable error kind for failed lookups.
                || err.to_string().starts_with("failed to lookup address")
        }
        _ => false,
    }
}

fn get(agent: &Agent, server: &str, id: &str) -> Result<String> {
    let url = format!("{}/{}", jobs_url(server), encode_job_id(id)?);
    let response = agent
        .get(&url)
        .call()
        .with_context(|| format!("request to {url} failed"))?;
    read_job(response)
}

/// Percent-encodes a job id as a single path segment, rejecting ids that cannot be one.
fn encode_job_id(id: &str) -> Result<String> {
    if matches!(id, "" | "." | "..") || id.contains('/') {
        bail!("invalid job id {id:?}: must not be empty, \".\", \"..\" or contain \"/\"");
    }
    Ok(id
        .bytes()
        .map(|byte| match byte {
            // The unreserved characters of RFC 3986.
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'.' | b'_' | b'~' => {
                char::from(byte).to_string()
            }
            _ => format!("%{byte:02X}"),
        })
        .collect())
}

/// Returns the job exactly as the server wrote it, or an error describing the response.
fn read_job(mut response: Response<ureq::Body>) -> Result<String> {
    let status = response.status();
    let body = response
        .body_mut()
        .with_config()
        .limit(MAX_RESPONSE_BYTES)
        .read_to_vec();
    if !status.is_success() {
        // The status is worth reporting even if the body cannot be read.
        let detail = match body {
            Ok(body) => describe_error_body(&body),
            Err(err) => format!("could not read the response body: {err}"),
        };
        bail!("server returned {}: {detail}", describe_status(status));
    }
    let body = body.context("could not read the response")?;
    let job: &RawValue = serde_json::from_slice(&body).with_context(|| {
        format!(
            "server returned {} with invalid JSON",
            describe_status(status)
        )
    })?;
    if !job.get().starts_with('{') {
        bail!(
            "server returned {} without a job: {}",
            describe_status(status),
            snippet(&body)
        );
    }
    Ok(job.get().to_owned())
}

fn describe_status(status: StatusCode) -> String {
    match status.canonical_reason() {
        Some(reason) => format!("{} {reason}", status.as_u16()),
        None => status.as_u16().to_string(),
    }
}

/// Describes an `Error` body, or whatever a proxy or a broken server sent instead.
fn describe_error_body(body: &[u8]) -> String {
    if let Ok(error) = serde_json::from_slice::<serde_json::Value>(body)
        && let (Some(code), Some(message)) = (error["code"].as_str(), error["message"].as_str())
    {
        return escape_control(&format!("{code}: {message}"));
    }
    if body.trim_ascii().is_empty() {
        return "empty response body".to_owned();
    }
    format!("unexpected response body: {}", snippet(body))
}

/// Escapes control characters, so that a message stays on one line and cannot drive the terminal.
fn escape_control(text: &str) -> String {
    text.chars()
        .map(|c| match c {
            c if c.is_control() => c.escape_default().to_string(),
            c => c.to_string(),
        })
        .collect()
}

/// Quotes the start of a body on one line, with control characters escaped.
fn snippet(body: &[u8]) -> String {
    let text = String::from_utf8_lossy(body);
    let text = text.trim();
    let start: String = text.chars().take(MAX_SNIPPET_CHARS).collect();
    let ellipsis = if start.len() < text.len() { "..." } else { "" };
    format!("{start:?}{ellipsis}")
}

/// Like `println!`, but reports a closed pipe as an error instead of panicking.
fn print_line(line: &str) -> Result<()> {
    writeln!(io::stdout(), "{line}").context("could not write to stdout")
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    let agent: Agent = agent_config(REQUEST_TIMEOUT).build().into();
    let result = match &cli.command {
        Command::Health => health(&cli.server),
        Command::Submit { job_type, payload } => submit(&agent, &cli.server, job_type, payload)
            .and_then(|job| print_line(&job).context("the job was created"))
            .context("failed to submit job"),
        Command::Get { id } => get(&agent, &cli.server, id)
            .and_then(|job| print_line(&job))
            .context("failed to get job"),
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) => {
            eprintln!("error: {err:#}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    use clap::CommandFactory;

    #[test]
    fn cli_definition_is_valid() {
        Cli::command().debug_assert();
    }

    #[test]
    fn health_fails_when_server_is_unreachable() {
        // Port 1 is reserved and nothing listens on it.
        assert!(health("http://127.0.0.1:1").is_err());
    }

    #[test]
    fn requests_time_out() {
        // Connections are queued by the OS but never answered.
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let server = format!("http://{}", listener.local_addr().unwrap());
        // Proxy variables from the developer's shell must not affect the test.
        let agent: Agent = agent_config(Duration::from_millis(200))
            .proxy(None)
            .build()
            .into();

        let message = format!("{:#}", get(&agent, &server, "abc").unwrap_err());
        assert!(message.contains("timeout"), "{message}");

        let result = submit(&agent, &server, "email.send", "null");
        let message = format!("{:#}", result.unwrap_err());
        assert!(message.contains("timeout"), "{message}");
        assert!(message.contains("may still have been created"), "{message}");
    }

    #[test]
    fn only_errors_before_sending_prove_the_job_was_not_created() {
        let lookup = "failed to lookup address information: Name or service not known";
        for err in [
            ureq::Error::Timeout(Timeout::Resolve),
            ureq::Error::Timeout(Timeout::Connect),
            ureq::Error::HostNotFound,
            io::Error::other(lookup).into(),
        ] {
            assert!(was_never_sent(&err), "{err}");
        }
        for err in [
            ureq::Error::Timeout(Timeout::Global),
            io::Error::from(ErrorKind::HostUnreachable).into(),
            io::Error::from(ErrorKind::NetworkUnreachable).into(),
        ] {
            assert!(!was_never_sent(&err), "{err}");
        }
    }
}
