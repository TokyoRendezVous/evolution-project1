use std::process::ExitCode;

use anyhow::{Context, Result, bail};
use clap::{Parser, Subcommand};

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

fn main() -> ExitCode {
    let cli = Cli::parse();
    let result = match cli.command {
        Command::Health => health(&cli.server),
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
}
