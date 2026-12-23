use std::io::{self, Write};
use std::process::ExitCode;
use std::time::Duration;

use anyhow::{Context, Result, bail};
use clap::{Parser, Subcommand};
use serde_json::value::RawValue;
use ureq::Agent;
use ureq::http::{Response, StatusCode};

/// Limit for a whole request, from connecting to reading the last byte of the response.
const REQUEST_TIMEOUT: Duration = Duration::from_secs(30);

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

fn new_agent(timeout: Duration) -> Agent {
    Agent::config_builder()
        // Error responses must stay readable: their body says what went wrong.
        .http_status_as_error(false)
        // The API never redirects, and following one would turn a POST into a GET.
        .max_redirects(0)
        .timeout_global(Some(timeout))
        .build()
        .into()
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
        .send(&body)
        .with_context(|| format!("request to {url} failed"))?;
    read_job(response)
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
    let body = response.body_mut().read_to_vec();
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
        return format!("{code}: {message}");
    }
    if body.trim_ascii().is_empty() {
        return "empty response body".to_owned();
    }
    format!("unexpected response body: {}", snippet(body))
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
    let agent = new_agent(REQUEST_TIMEOUT);
    let result = match &cli.command {
        Command::Health => health(&cli.server),
        Command::Submit { job_type, payload } => submit(&agent, &cli.server, job_type, payload)
            .and_then(|job| print_line(&job))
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
        let agent = new_agent(Duration::from_millis(200));

        for result in [
            submit(&agent, &server, "email.send", "null"),
            get(&agent, &server, "abc"),
        ] {
            let message = format!("{:#}", result.unwrap_err());
            assert!(message.contains("timeout"), "{message}");
        }
    }
}
