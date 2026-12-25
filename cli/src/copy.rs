use portstride_engine::schedule::{MOST_WORKERS, Strategy};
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

const USAGE: &str = "Usage: portstride copy <file or folder>... --destination <folder> [--workers <1-16>] --accept-metadata-loss";
const METADATA: &str = "Portstride copies file contents only. Dates, permissions, ACLs, extended attributes and other metadata are not copied. This includes the mark macOS uses to warn about downloaded files, so treat copies of downloads with care. Add --accept-metadata-loss to continue on those terms.";

struct Arguments {
    sources: Vec<PathBuf>,
    destination: PathBuf,
    workers: Option<usize>,
    accepted: bool,
}
fn parse(mut args: impl Iterator<Item = OsString>) -> Result<Arguments, String> {
    let (mut sources, mut destination, mut accepted) = (Vec::new(), None, false);
    let mut workers = None;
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
        } else if !positional_only && arg == "--workers" {
            if workers.is_some() {
                return Err("Workers were specified more than once.".into());
            }
            let count = args
                .next()
                .and_then(|value| value.to_str()?.parse().ok())
                .filter(|count| (1..=MOST_WORKERS).contains(count));
            workers = Some(count.ok_or("--workers needs a whole number from 1 to 16.")?);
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
        workers,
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
/// Say how many files are copied at once, and why.
fn describe(strategy: &Strategy) -> String {
    let has = |code| strategy.reasons.contains(&code);
    let reason = if has("USER_SELECTED") {
        "as you chose"
    } else if has("ROTATIONAL_DEVICE") {
        "a hard disk is involved, and it is faster that way"
    } else if has("CAPABILITY_UNCERTAIN_FALLBACK") {
        "the type of a drive is unknown, or it is on a network"
    } else if has("MANY_INDEPENDENT_FILES") {
        "the drives are solid-state"
    } else {
        "there is only one"
    };
    match (strategy.start, strategy.max) {
        (_, 1) if has("MANY_INDEPENDENT_FILES") => {
            "Copying one file at a time: few files may be open at once.".to_owned()
        }
        (_, 1) => format!("Copying one file at a time: {reason}."),
        (start, max) if start == max => {
            format!("Copying up to {max} files at a time: {reason}.")
        }
        (start, max) => {
            format!("Copying up to {max} files at a time, starting with {start}: {reason}.")
        }
    }
}
fn show_progress(progress: Progress, files: usize, bytes: u64) {
    // A total of zero bytes has nothing to measure.
    let percent = (u128::from(progress.bytes_done) * 100)
        .checked_div(u128::from(bytes))
        .unwrap_or(100);
    let _ = write!(
        std::io::stderr(),
        "\r{percent:>3}%  {} of {files} files, {} of {bytes} bytes, {} active   ",
        progress.files_done,
        progress.bytes_done,
        progress.active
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
    let prepared = match prepare(
        &arguments.sources,
        &arguments.destination,
        arguments.workers,
        cancel,
    ) {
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
    if files > 1 {
        let strategy = prepared.strategy();
        say!(std::io::stdout(), "{}", describe(strategy));
        if arguments
            .workers
            .is_some_and(|asked| asked.min(files) > strategy.max)
        {
            say!(
                std::io::stdout(),
                "That is fewer than you chose, because of the limit on open files."
            );
        }
    }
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
            Status::Stopped => {
                waiting += 1;
                Some("Stopped because another item failed".to_owned())
            }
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
