use portstride_platform_macos::copy::{
    MetadataLossAccepted, Progress, Status, cancel_on_interrupt, prepare,
};
use std::{
    ffi::OsString,
    io::{IsTerminal, Write},
    path::PathBuf,
    process::ExitCode,
    sync::atomic::Ordering,
    time::{Duration, Instant},
};

const USAGE: &str =
    "Usage: portstride copy <file or folder>... --destination <folder> --accept-metadata-loss";
const METADATA: &str = "Portstride copies file contents only. Dates, permissions, ACLs, extended attributes and other metadata are not copied. This includes the mark macOS uses to warn about downloaded files, so treat copies of downloads with care. Add --accept-metadata-loss to continue on those terms.";

struct Arguments {
    sources: Vec<PathBuf>,
    destination: PathBuf,
    accepted: bool,
}
fn parse(mut args: impl Iterator<Item = OsString>) -> Result<Arguments, String> {
    let (mut sources, mut destination, mut accepted) = (Vec::new(), None, false);
    let mut positional_only = false;
    while let Some(arg) = args.next() {
        if !positional_only && arg == "--" {
            positional_only = true;
        } else if !positional_only && arg == "--accept-metadata-loss" {
            accepted = true;
        } else if !positional_only && arg == "--destination" {
            if destination.is_some() {
                return Err("Destination was specified more than once.".into());
            }
            destination = Some(args.next().ok_or("Missing destination path.")?.into());
        } else if !positional_only && arg.to_string_lossy().starts_with('-') {
            return Err("Unknown option; use -- before source paths beginning with a dash.".into());
        } else {
            sources.push(arg.into());
        }
    }
    if sources.is_empty() {
        return Err(USAGE.into());
    }
    Ok(Arguments {
        sources,
        destination: destination.ok_or("Missing --destination.")?,
        accepted,
    })
}
fn plural(count: usize) -> String {
    format!("{count} file{}", if count == 1 { "" } else { "s" })
}
// Losing the terminal or a pipe must not interrupt a copy or its cleanup.
macro_rules! say {
    ($stream:expr $(, $($text:tt)+)?) => {
        let _ = writeln!($stream $(, $($text)+)?);
    };
}
fn show_progress(progress: Progress, files: usize, bytes: u64) {
    // A total of zero bytes has nothing to measure.
    let percent = (u128::from(progress.bytes_done) * 100)
        .checked_div(u128::from(bytes))
        .unwrap_or(100);
    let _ = write!(
        std::io::stderr(),
        "\r{percent:>3}%  {} of {files} files, {} of {bytes} bytes",
        progress.files_done,
        progress.bytes_done
    );
    let _ = std::io::stderr().flush();
}

pub fn run(args: impl Iterator<Item = OsString>) -> Result<ExitCode, String> {
    let arguments = parse(args)?;
    if !arguments.accepted {
        return Err(METADATA.into());
    }
    let cancel =
        cancel_on_interrupt().map_err(|error| format!("Cannot handle interruption: {error}"))?;
    let prepared = match prepare(&arguments.sources, &arguments.destination, cancel) {
        Ok(prepared) => prepared,
        Err(refusal) => {
            // Debug formatting escapes control characters in untrusted names.
            say!(std::io::stderr(), "{:?}: {}", refusal.path, refusal.reason);
            say!(std::io::stderr(), "Nothing was copied.");
            return Ok(ExitCode::from(1));
        }
    };
    let (files, bytes) = (prepared.files, prepared.bytes);
    say!(
        std::io::stdout(),
        "Copying {}, {bytes} bytes, to {:?}. Do not change the source or destination until it finishes.",
        plural(files),
        prepared.destination()
    );
    if !prepared.free_space_known {
        say!(
            std::io::stdout(),
            "The destination did not report its free space, so it could not be checked."
        );
    }
    let terminal = std::io::stderr().is_terminal();
    let mut shown: Option<Instant> = None;
    let report = prepared.run(MetadataLossAccepted, cancel, &mut |progress| {
        if terminal && shown.is_none_or(|last| last.elapsed() >= Duration::from_millis(100)) {
            show_progress(progress, files, bytes);
            shown = Some(Instant::now());
        }
    });
    if shown.is_some() {
        say!(std::io::stderr());
    }
    let (mut waiting, mut sidecars, mut reserved) = (0usize, 0usize, 0usize);
    for item in &report.items {
        let line = match &item.status {
            Status::Copied { reserved: true, .. } => {
                reserved += 1;
                None
            }
            Status::Copied { .. } | Status::FolderCreated => None,
            Status::MetadataNotCopied => {
                sidecars += 1;
                None
            }
            Status::NotCopied(reason) => Some(format!("Not copied ({reason})")),
            Status::Failed(reason) => Some(format!("Failed ({reason})")),
            Status::Cancelled => Some("Cancelled".to_owned()),
            Status::Stopped => Some("Stopped because another item failed".to_owned()),
            Status::NotAttempted => {
                waiting += 1;
                Some("Not attempted".to_owned())
            }
        };
        if let Some(line) = line {
            say!(std::io::stdout(), "{line}: {:?}", item.path);
        }
        if let Some(residue) = &item.residue {
            say!(std::io::stdout(), "  Check this: {residue}");
        }
    }
    say!(
        std::io::stdout(),
        "{} copied and verified.",
        plural(report.copied())
    );
    if reserved > 0 {
        say!(
            std::io::stdout(),
            "This drive cannot protect the final rename fully, so a slightly weaker method was used. See docs/copy.md."
        );
    }
    if sidecars > 0 {
        let (s, were) = if sidecars == 1 {
            ("", "was")
        } else {
            ("s", "were")
        };
        say!(
            std::io::stdout(),
            "{sidecars} hidden macOS metadata file{s} (._) {were} not copied, as you accepted."
        );
    }
    if report.complete() {
        return Ok(ExitCode::SUCCESS);
    }
    let interrupted = report
        .items
        .iter()
        .any(|item| matches!(item.status, Status::Cancelled | Status::NotAttempted));
    if interrupted && cancel.load(Ordering::Relaxed) {
        say!(std::io::stdout(), "Stopped at your request.");
    } else if waiting > 0 {
        say!(std::io::stdout(), "Stopped at the first failure.");
    }
    let kept = report
        .items
        .iter()
        .any(|item| matches!(item.status, Status::Copied { .. } | Status::FolderCreated));
    if kept {
        say!(
            std::io::stdout(),
            "Items already copied remain in the destination."
        );
    }
    say!(
        std::io::stdout(),
        "The copy is incomplete. Portstride did not change the source."
    );
    Ok(ExitCode::from(3))
}
