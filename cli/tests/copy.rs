#![cfg(target_os = "macos")]
#[path = "../../test-support/fixture.rs"]
mod test_fixture;
use std::{
    fs,
    os::unix::fs::{PermissionsExt, symlink},
    path::{Path, PathBuf},
    process::{Command, Output, Stdio},
    time::{Duration, Instant},
};
use test_fixture::fixture;

fn setup() -> (PathBuf, PathBuf, PathBuf) {
    let root = fixture();
    let (source, destination) = (root.join("from"), root.join("to"));
    fs::create_dir(&source).unwrap();
    fs::create_dir(&destination).unwrap();
    // An ordinary folder, readable by others, as real destinations are.
    fs::set_permissions(&destination, fs::Permissions::from_mode(0o755)).unwrap();
    (root, source, destination)
}
fn command(sources: &[&Path], destination: &Path) -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_portstride"));
    command
        .arg("copy")
        .args(sources)
        .arg("--destination")
        .arg(destination);
    command
}
fn copy(sources: &[&Path], destination: &Path) -> Output {
    command(sources, destination)
        .arg("--accept-metadata-loss")
        .output()
        .unwrap()
}
fn text(output: &Output) -> String {
    format!(
        "{}{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    )
}
fn entries(directory: &Path) -> Vec<String> {
    let mut names: Vec<_> = fs::read_dir(directory)
        .unwrap()
        .map(|entry| entry.unwrap().file_name().to_string_lossy().into_owned())
        .collect();
    names.sort();
    names
}

#[test]
fn copies_ordinary_files_and_folders() {
    let (_, source, destination) = setup();
    let folder = source.join("My Photos");
    fs::create_dir(&folder).unwrap();
    fs::create_dir(folder.join("empty folder")).unwrap();
    let names = [
        "Résumé (final).txt",
        ".hidden",
        "日本語.txt",
        "a & b's.txt",
        "UPPER",
    ];
    for name in names {
        fs::write(folder.join(name), name).unwrap();
    }
    for i in 0..100 {
        fs::create_dir(folder.join(format!("day {i}"))).unwrap();
        fs::write(folder.join(format!("day {i}/note")), [i]).unwrap();
    }
    let single = source.join("single file.bin");
    fs::write(&single, vec![7; 3_000_000]).unwrap();
    let output = copy(&[&folder, &single], &destination);
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
    assert!(
        text(&output).contains("106 files copied"),
        "{}",
        text(&output)
    );
    let copied = destination.join("My Photos");
    for name in names {
        assert_eq!(fs::read(copied.join(name)).unwrap(), name.as_bytes());
        assert_eq!(fs::read(folder.join(name)).unwrap(), name.as_bytes());
    }
    for i in 0..100 {
        assert_eq!(fs::read(copied.join(format!("day {i}/note"))).unwrap(), [i]);
    }
    assert!(copied.join("empty folder").is_dir());
    assert_eq!(
        fs::read(destination.join("single file.bin")).unwrap(),
        fs::read(&single).unwrap()
    );
    assert_eq!(entries(&destination), ["My Photos", "single file.bin"]);
}

#[test]
fn requires_explicit_acceptance_of_metadata_loss() {
    let (_, source, destination) = setup();
    fs::write(source.join("file"), b"data").unwrap();
    let output = command(&[&source.join("file")], &destination)
        .output()
        .unwrap();
    assert_eq!(output.status.code(), Some(2));
    assert!(text(&output).contains("--accept-metadata-loss"));
    assert!(entries(&destination).is_empty());
}

#[test]
fn any_existing_name_stops_everything_before_the_first_write() {
    let (_, source, destination) = setup();
    for name in ["a", "Report"] {
        fs::write(source.join(name), name).unwrap();
    }
    fs::write(destination.join("Report"), b"keep").unwrap();
    let output = copy(&[&source.join("a"), &source.join("Report")], &destination);
    assert_eq!(output.status.code(), Some(1), "{}", text(&output));
    assert!(text(&output).contains("Report"));
    assert_eq!(entries(&destination), ["Report"]);
    assert_eq!(fs::read(destination.join("Report")).unwrap(), b"keep");
}

#[test]
fn links_inside_a_folder_are_listed_and_the_rest_is_copied() {
    let (_, source, destination) = setup();
    let folder = source.join("folder");
    fs::create_dir(&folder).unwrap();
    fs::write(folder.join("file"), b"data").unwrap();
    symlink("file", folder.join("shortcut")).unwrap();
    fs::write(folder.join("twin"), b"twin").unwrap();
    fs::hard_link(folder.join("twin"), folder.join("twin2")).unwrap();
    let output = copy(&[&folder], &destination);
    assert_eq!(output.status.code(), Some(3), "{}", text(&output));
    for name in ["shortcut", "twin", "twin2"] {
        assert!(text(&output).contains(&format!("folder/{name}")));
    }
    assert_eq!(entries(&destination.join("folder")), ["file"]);
}

#[test]
fn refusals_before_writing() {
    let (root, source, destination) = setup();
    fs::write(source.join("file"), b"data").unwrap();
    symlink("file", source.join("link")).unwrap();
    fs::create_dir_all(source.join("outer/inner")).unwrap();
    fs::create_dir(root.join("other")).unwrap();
    fs::write(root.join("other/FILE"), b"other").unwrap();
    fs::create_dir(source.join("odd")).unwrap();
    fs::write(source.join("odd/bad\u{1b}[2J"), b"x").unwrap();
    let shared = root.join("shared");
    fs::create_dir(&shared).unwrap();
    fs::set_permissions(&shared, fs::Permissions::from_mode(0o777)).unwrap();
    let file = source.join("file");
    let cases: Vec<(&str, Vec<PathBuf>, PathBuf)> = vec![
        ("link", vec![source.join("link")], destination.clone()),
        (
            "inside",
            vec![source.join("outer")],
            source.join("outer/inner"),
        ),
        (
            "same name",
            vec![file.clone(), root.join("other/FILE")],
            destination.clone(),
        ),
        ("name", vec![source.join("odd")], destination.clone()),
        ("other users", vec![file.clone()], shared.clone()),
        ("missing", vec![source.join("missing")], destination.clone()),
        ("nowhere", vec![file.clone()], root.join("nowhere")),
    ];
    for (expected, sources, target) in cases {
        let sources: Vec<&Path> = sources.iter().map(PathBuf::as_path).collect();
        let output = copy(&sources, &target);
        let message = text(&output);
        assert_eq!(output.status.code(), Some(1), "{expected}: {message}");
        assert!(message.contains(expected), "{expected}: {message}");
        assert!(
            !message.contains('\u{1b}'),
            "control characters must be escaped"
        );
        assert!(message.contains("Nothing was copied"), "{message}");
    }
    assert!(entries(&destination).is_empty());
    assert!(entries(&shared).is_empty());
}

#[test]
fn unreadable_file_stops_and_reports_the_rest() {
    let (_, source, destination) = setup();
    let folder = source.join("folder");
    fs::create_dir(&folder).unwrap();
    for name in ["a", "b", "c"] {
        fs::write(folder.join(name), name).unwrap();
    }
    fs::set_permissions(folder.join("b"), fs::Permissions::from_mode(0o000)).unwrap();
    let output = command(&[&folder], &destination)
        .args(["--accept-metadata-loss", "--workers", "1"])
        .output()
        .unwrap();
    assert_eq!(output.status.code(), Some(3), "{}", text(&output));
    assert!(text(&output).contains("folder/b"));
    assert!(text(&output).contains("folder/c"));
    assert_eq!(entries(&destination.join("folder")), ["a"]);
}

#[test]
fn a_failure_among_several_workers_leaves_only_complete_files() {
    let (_, source, destination) = setup();
    let folder = source.join("folder");
    fs::create_dir(&folder).unwrap();
    for number in 10..60 {
        fs::write(folder.join(format!("f{number}")), vec![number; 300_000]).unwrap();
    }
    let bad = folder.join("f35");
    fs::set_permissions(&bad, fs::Permissions::from_mode(0o000)).unwrap();
    let output = command(&[&folder], &destination)
        .args(["--accept-metadata-loss", "--workers", "8"])
        .output()
        .unwrap();
    let said = text(&output);
    assert_eq!(output.status.code(), Some(3), "{said}");
    assert!(
        said.contains("Failed") && said.contains("folder/f35"),
        "{said}"
    );
    assert!(said.contains("Stopped at the first failure."), "{said}");
    let copied = entries(&destination.join("folder"));
    assert!(copied.len() < 49, "{said}");
    for number in 10..60 {
        let name = format!("f{number}");
        // Each file is complete, or absent and named in the report.
        if copied.contains(&name) {
            let bytes = fs::read(destination.join("folder").join(&name)).unwrap();
            assert_eq!(bytes, vec![number; 300_000]);
        } else {
            assert!(said.contains(&format!("folder/{name}\"")), "{name}: {said}");
        }
    }
    assert!(
        copied.iter().all(|name| name.starts_with('f')),
        "{copied:?}"
    );
}

#[test]
fn interrupt_stops_safely() {
    let (_, source, destination) = setup();
    let big = source.join("big");
    fs::File::create(&big).unwrap().set_len(1 << 30).unwrap();
    let mut child = command(&[&big], &destination)
        .arg("--accept-metadata-loss")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let start = Instant::now();
    while entries(&destination).is_empty() {
        assert!(
            start.elapsed() < Duration::from_secs(20),
            "copy never began"
        );
        assert!(child.try_wait().unwrap().is_none(), "copy ended early");
        std::thread::sleep(Duration::from_millis(5));
    }
    // Shells make background jobs ignore SIGINT, and the command respects that, so
    // use SIGTERM, which shares its handler, to keep this test independent of them.
    let pid = child.id().to_string();
    assert!(
        Command::new("/bin/kill")
            .args(["-TERM", &pid])
            .status()
            .unwrap()
            .success()
    );
    let output = child.wait_with_output().unwrap();
    assert_eq!(output.status.code(), Some(3), "{}", text(&output));
    assert!(text(&output).contains("Stopped"), "{}", text(&output));
    assert!(entries(&destination).is_empty());
    assert_eq!(fs::metadata(&big).unwrap().len(), 1 << 30);
}

fn shell(script: &str, sources: &[PathBuf], destination: &Path) -> Output {
    Command::new("/bin/sh")
        .args(["-c", script, "sh", env!("CARGO_BIN_EXE_portstride"), "copy"])
        .args(sources)
        .arg("--accept-metadata-loss")
        .arg("--destination")
        .arg(destination)
        .output()
        .unwrap()
}

#[test]
fn many_sources_work_with_few_open_files() {
    let (_, source, destination) = setup();
    let sources: Vec<PathBuf> = (0..200).map(|i| source.join(format!("f{i}"))).collect();
    for path in &sources {
        fs::write(path, b"x").unwrap();
    }
    let output = shell("ulimit -n 40; exec \"$@\"", &sources, &destination);
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
    assert_eq!(entries(&destination).len(), 200);
}

#[test]
fn closed_output_does_not_abort_the_copy() {
    let (_, source, destination) = setup();
    let file = source.join("file");
    fs::write(&file, b"data").unwrap();
    // Both streams go to a pipe whose reader has already exited.
    let script = "{ sleep 0.3; \"$@\" 2>&1; echo $? > \"$PORTSTRIDE_TEST_CODE\"; } | /usr/bin/true";
    let code = source.join("code");
    Command::new("/bin/sh")
        .env("PORTSTRIDE_TEST_CODE", &code)
        .args(["-c", script, "sh", env!("CARGO_BIN_EXE_portstride"), "copy"])
        .arg(&file)
        .arg("--accept-metadata-loss")
        .arg("--destination")
        .arg(&destination)
        .status()
        .unwrap();
    assert_eq!(fs::read_to_string(code).unwrap().trim(), "0");
    assert_eq!(entries(&destination), ["file"]);
}

#[test]
fn inherited_ignored_hangup_stays_ignored() {
    let (_, source, destination) = setup();
    let big = source.join("big");
    fs::File::create(&big)
        .unwrap()
        .set_len(48 * 1024 * 1024)
        .unwrap();
    let script = "trap '' HUP; \"$@\" & p=$!; \
        while [ -z \"$(ls -A \"$PORTSTRIDE_TEST_TO\")\" ]; do sleep 0.01; done; \
        kill -HUP $p; wait $p";
    let output = Command::new("/bin/sh")
        .env("PORTSTRIDE_TEST_TO", &destination)
        .args(["-c", script, "sh", env!("CARGO_BIN_EXE_portstride"), "copy"])
        .arg(&big)
        .arg("--accept-metadata-loss")
        .arg("--destination")
        .arg(&destination)
        .output()
        .unwrap();
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
    assert_eq!(entries(&destination), ["big"]);
}

#[test]
fn folder_icons_are_listed_and_long_unicode_names_are_copied() {
    let (_, source, destination) = setup();
    let folder = source.join("folder");
    fs::create_dir(&folder).unwrap();
    fs::write(folder.join("Icon\r"), b"").unwrap();
    let long = "日".repeat(100);
    fs::write(folder.join(&long), b"long").unwrap();
    let output = copy(&[&folder], &destination);
    assert_eq!(output.status.code(), Some(3), "{}", text(&output));
    assert!(text(&output).contains("folder icon"), "{}", text(&output));
    assert!(!text(&output).contains("Stopped"), "{}", text(&output));
    assert_eq!(entries(&destination.join("folder")), [long]);
}

#[test]
fn paths_too_long_for_the_destination_are_refused_first() {
    let (_, source, destination) = setup();
    let part = "n".repeat(120);
    // Short enough to exist at the source, too long below a deep destination.
    let mut deep = source.join("top");
    fs::create_dir(&deep).unwrap();
    while deep.as_os_str().len() + part.len() + 1 < 1000 {
        deep.push(&part);
        fs::create_dir(&deep).unwrap();
    }
    let mut target = destination.clone();
    for _ in 0..3 {
        target.push(&part);
        fs::create_dir(&target).unwrap();
    }
    let output = copy(&[&source.join("top")], &target);
    assert_eq!(output.status.code(), Some(1), "{}", text(&output));
    assert!(text(&output).contains("too long"), "{}", text(&output));
    assert!(entries(&target).is_empty());
}

#[test]
fn partial_folders_are_pointed_out() {
    let (_, source, destination) = setup();
    let folder = source.join("folder");
    fs::create_dir(&folder).unwrap();
    fs::write(folder.join("a"), b"a").unwrap();
    fs::set_permissions(folder.join("a"), fs::Permissions::from_mode(0o000)).unwrap();
    let output = copy(&[&folder], &destination);
    assert_eq!(output.status.code(), Some(3));
    assert!(text(&output).contains("remain in the destination"));
    assert!(text(&output).contains("Portstride did not change the source"));
}

#[test]
fn a_killed_copy_never_looks_finished_and_can_be_repeated() {
    let (_, source, destination) = setup();
    let big = source.join("big");
    fs::File::create(&big)
        .unwrap()
        .set_len(48 * 1024 * 1024)
        .unwrap();
    let mut child = command(&[&big], &destination)
        .arg("--accept-metadata-loss")
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    let start = Instant::now();
    while entries(&destination).is_empty() {
        assert!(start.elapsed() < Duration::from_secs(20));
        std::thread::sleep(Duration::from_millis(2));
    }
    child.kill().unwrap();
    assert_eq!(
        child.wait().unwrap().code(),
        None,
        "copy ended before the kill"
    );
    let left = entries(&destination);
    assert_eq!(left.len(), 1);
    assert!(left[0].starts_with(".portstride-"), "{left:?}");
    assert_eq!(fs::metadata(&big).unwrap().len(), 48 * 1024 * 1024);

    let output = copy(&[&big], &destination);
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
    assert_eq!(entries(&destination), [left[0].clone(), "big".into()]);
}

#[test]
fn a_failed_write_leaves_no_partial_file() {
    let (_, source, destination) = setup();
    let folder = source.join("folder");
    fs::create_dir(&folder).unwrap();
    fs::write(folder.join("a"), b"small").unwrap();
    fs::write(folder.join("b"), vec![1; 4 << 20]).unwrap();
    fs::write(folder.join("c"), b"later").unwrap();
    // The system refuses to grow any file past 1 MiB, as a full disk would.
    let output = shell(
        "trap '' XFSZ; ulimit -f 2048; exec \"$@\" --workers 1",
        std::slice::from_ref(&folder),
        &destination,
    );
    assert_eq!(output.status.code(), Some(3), "{}", text(&output));
    assert!(text(&output).contains("Failed"), "{}", text(&output));
    assert!(text(&output).contains("Not attempted: \"folder/c\""));
    assert_eq!(entries(&destination.join("folder")), ["a"]);
}

#[test]
fn macos_sidecars_are_counted_as_accepted_metadata_loss() {
    let (_, source, destination) = setup();
    let folder = source.join("folder");
    fs::create_dir(&folder).unwrap();
    // Version 2 with one empty resource fork entry.
    let mut header = vec![0, 5, 0x16, 7, 0, 2, 0, 0];
    header.extend([0; 16]);
    header.extend([0, 1, 0, 0, 0, 2, 0, 0, 0, 38, 0, 0, 0, 0]);
    fs::write(folder.join("photo"), b"photo").unwrap();
    fs::write(folder.join("._photo"), &header).unwrap();
    let output = copy(&[&folder], &destination);
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
    assert!(
        text(&output).contains("1 hidden macOS metadata file (._) was not copied"),
        "{}",
        text(&output)
    );
    assert_eq!(entries(&destination.join("folder")), ["photo"]);

    // Without its main file, or without the format's header, it may be real data.
    let other = source.join("other");
    fs::create_dir(&other).unwrap();
    fs::write(other.join("._alone"), &header).unwrap();
    fs::write(other.join("notes"), b"notes").unwrap();
    fs::write(other.join("._notes"), b"my own text").unwrap();
    let output = copy(&[&other], &destination);
    assert_eq!(output.status.code(), Some(3), "{}", text(&output));
    for name in ["other/._alone", "other/._notes"] {
        assert!(text(&output).contains(name), "{}", text(&output));
    }
}

#[test]
fn an_existing_name_is_described_as_such() {
    let (_, source, destination) = setup();
    fs::write(source.join("file"), b"new").unwrap();
    fs::write(destination.join("file"), b"old").unwrap();
    let output = copy(&[&source.join("file")], &destination);
    assert_eq!(output.status.code(), Some(1));
    assert!(text(&output).contains("already exists in the destination"));
    assert!(!text(&output).contains("differ only"), "{}", text(&output));
}

#[test]
fn copies_do_not_inherit_access_for_others() {
    let (_, source, destination) = setup();
    let folder = source.join("folder");
    fs::create_dir(&folder).unwrap();
    fs::write(folder.join("private"), b"secret").unwrap();
    let rule = "everyone allow read,write,append,file_inherit,directory_inherit";
    assert!(
        Command::new("/bin/chmod")
            .args(["+a", rule])
            .arg(&destination)
            .status()
            .unwrap()
            .success()
    );
    let single = source.join("single");
    fs::write(&single, b"secret").unwrap();
    let output = copy(&[&folder, &single], &destination);
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
    let copied = destination.join("folder");
    let paths = [
        copied.clone(),
        copied.join("private"),
        destination.join("single"),
    ];
    for path in paths {
        let listing = Command::new("/bin/ls")
            .arg("-lde")
            .arg(&path)
            .output()
            .unwrap();
        assert!(!text(&listing).contains("allow"), "{}", text(&listing));
    }
}

#[test]
fn the_real_destination_is_shown_before_copying() {
    let (root, source, destination) = setup();
    fs::write(source.join("file"), b"data").unwrap();
    let link = root.join("link");
    symlink(&destination, &link).unwrap();
    let output = copy(&[&source.join("file")], &link);
    assert_eq!(output.status.code(), Some(0), "{}", text(&output));
    let real = fs::canonicalize(&destination).unwrap();
    assert!(
        text(&output).contains(real.to_str().unwrap()),
        "{}",
        text(&output)
    );
}

#[test]
fn sidecars_with_unexplained_data_are_listed() {
    let (_, source, destination) = setup();
    let folder = source.join("folder");
    fs::create_dir(&folder).unwrap();
    fs::write(folder.join("r"), b"r").unwrap();
    let mut data = vec![0, 5, 0x16, 7];
    data.extend(vec![9; 100_000]);
    fs::write(folder.join("._r"), data).unwrap();
    let output = copy(&[&folder], &destination);
    assert_eq!(output.status.code(), Some(3), "{}", text(&output));
    assert!(text(&output).contains("folder/._r"), "{}", text(&output));
}

#[test]
fn the_number_of_workers_can_be_chosen() {
    for workers in ["1", "8"] {
        let (_, source, destination) = setup();
        let folder = source.join("folder");
        fs::create_dir_all(folder.join("inner")).unwrap();
        for number in 0..70 {
            let place = if number % 2 == 0 { "" } else { "inner" };
            let bytes = vec![number as u8; number * 997];
            fs::write(folder.join(place).join(format!("f{number}")), bytes).unwrap();
        }
        let output = command(&[&folder], &destination)
            .args(["--accept-metadata-loss", "--workers", workers])
            .output()
            .unwrap();
        assert_eq!(output.status.code(), Some(0), "{}", text(&output));
        assert!(text(&output).contains("as you chose"), "{}", text(&output));
        for number in 0..70 {
            let place = if number % 2 == 0 { "" } else { "inner" };
            let copied = destination
                .join("folder")
                .join(place)
                .join(format!("f{number}"));
            assert_eq!(fs::read(copied).unwrap(), vec![number as u8; number * 997]);
        }
        assert_eq!(entries(&destination.join("folder")).len(), 36);
        assert_eq!(entries(&destination.join("folder/inner")).len(), 35);
    }
}

#[test]
fn an_impossible_number_of_workers_is_refused() {
    let (_, source, destination) = setup();
    let file = source.join("file");
    fs::write(&file, b"data").unwrap();
    for arguments in [
        &["--workers", "0"][..],
        &["--workers", "17"],
        &["--workers", "x"],
        &["--workers", "-1"],
        &["--workers"],
        &["--workers", "2", "--workers", "2"],
    ] {
        let output = command(&[&file], &destination)
            .arg("--accept-metadata-loss")
            .args(arguments)
            .output()
            .unwrap();
        assert_eq!(
            output.status.code(),
            Some(2),
            "{arguments:?}: {}",
            text(&output)
        );
        assert!(entries(&destination).is_empty());
    }
}

#[test]
fn interrupting_several_workers_leaves_only_complete_files() {
    let (_, source, destination) = setup();
    let folder = source.join("folder");
    fs::create_dir(&folder).unwrap();
    for number in 0..200u8 {
        fs::write(folder.join(format!("f{number}")), vec![number; 2 << 20]).unwrap();
    }
    let child = command(&[&folder], &destination)
        .args(["--accept-metadata-loss", "--workers", "8"])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let copied = destination.join("folder");
    let start = Instant::now();
    // Wait for the first saved files, while many others are in progress.
    while !copied.join("f0").exists() {
        assert!(start.elapsed() < Duration::from_secs(60));
        std::thread::sleep(Duration::from_millis(2));
    }
    let pid = child.id().to_string();
    let killed = Command::new("/bin/kill").args(["-TERM", &pid]).status();
    assert!(killed.unwrap().success());
    let output = child.wait_with_output().unwrap();
    let said = text(&output);
    assert_eq!(output.status.code(), Some(3), "{said}");
    assert!(said.contains("Stopped at your request."), "{said}");
    for number in 0..200u8 {
        let name = format!("f{number}");
        match fs::read(copied.join(&name)) {
            Ok(bytes) => assert!(bytes == vec![number; 2 << 20], "{name}"),
            Err(_) => assert!(said.contains(&format!("folder/{name}\"")), "{name}: {said}"),
        }
    }
    assert!(entries(&copied).iter().all(|name| name.starts_with('f')));
}
