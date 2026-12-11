// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.

use {
    crate::release::{
        RELEASE_TRIPLES, bootstrap_llvm, build_wanted_filenames, produce_install_only,
        produce_install_only_stripped,
    },
    anyhow::{Context, Result, anyhow},
    bytes::Bytes,
    clap::ArgMatches,
    futures::StreamExt,
    octocrab::{
        Octocrab, OctocrabBuilder,
        models::{repos::Release, workflows::WorkflowListArtifact},
        params::actions::ArchiveFormat,
    },
    rayon::prelude::*,
    reqwest::{Client, StatusCode, header::HeaderMap},
    reqwest_retry::{
        RetryDecision, RetryPolicy, Retryable, default_on_request_failure,
        policies::ExponentialBackoff,
    },
    sha2::{Digest, Sha256},
    std::{
        cell::{Cell, RefCell},
        collections::{BTreeMap, BTreeSet, HashMap, VecDeque},
        io::Cursor,
        path::{Path, PathBuf},
        str::FromStr,
        time::{Duration, SystemTime},
    },
    tokio::time::{Instant, sleep_until},
    url::Url,
    zip_codec::{DecodePolicy, Member, ZipArchive},
};

/// Per-file state. A timeout on one file must not lengthen the release-wide cooldown.
#[derive(Default)]
struct UploadRetries {
    rate_limits: u32,
    retried_unknown_403: bool,
}

impl UploadRetries {
    // https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api#exceeding-the-rate-limit
    fn retry_response(
        &mut self,
        pacer: &UploadPacer,
        status: StatusCode,
        headers: &HeaderMap,
        body: &str,
    ) -> bool {
        match status {
            StatusCode::REQUEST_TIMEOUT => return true,
            StatusCode::FORBIDDEN | StatusCode::TOO_MANY_REQUESTS => {}
            _ => return false,
        }

        let message = body.to_ascii_lowercase();
        if status == StatusCode::FORBIDDEN
            && (message.contains("permission denied")
                || message.contains("not have permission")
                || message.contains("resource not accessible")
                || message.contains("write access to repository not granted"))
        {
            return false;
        }

        let seconds = |name: &str| headers.get(name)?.to_str().ok()?.parse::<u32>().ok();
        let exhausted = seconds("x-ratelimit-remaining") == Some(0);
        let mut retry_after = seconds("retry-after").map(|s| Duration::from_secs(s.into()));
        if retry_after.is_none()
            && exhausted
            && let Some(reset) = seconds("x-ratelimit-reset")
        {
            let reset = SystemTime::UNIX_EPOCH + Duration::from_secs(reset.into());
            retry_after = reset.duration_since(SystemTime::now()).ok();
        }

        // GitHub can signal a secondary limit in the body alone.
        let delay = if status == StatusCode::TOO_MANY_REQUESTS
            || retry_after.is_some()
            || exhausted
            || message.contains("secondary rate limit")
            || message.contains("rate limit exceeded")
            || message.contains("abuse detection")
        {
            let delay = retry_after
                .unwrap_or_else(|| Duration::from_secs(60 * 2_u64.pow(self.rate_limits)));
            self.rate_limits += 1;
            delay
        } else {
            // Give an unfamiliar or unreadable 403 one chance to recover.
            if self.retried_unknown_403 {
                return false;
            }
            self.retried_unknown_403 = true;
            Duration::from_secs(60)
        };
        pacer.pause_until(Instant::now() + delay);
        eprintln!("HTTP {status}: pausing GitHub uploads for {delay:?}");
        true
    }
}

/// Share a rolling window and cooldown across all uploads and retries.
#[derive(Default)]
struct UploadPacer {
    starts: RefCell<VecDeque<Instant>>,
    cooldown: Cell<Option<Instant>>,
}

impl UploadPacer {
    fn pause_until(&self, until: Instant) {
        self.cooldown.set(self.cooldown.get().max(Some(until)));
    }

    fn reserve(&self, now: Instant) -> Result<(), Instant> {
        if let Some(until) = self.cooldown.get().filter(|&t| t > now) {
            return Err(until);
        }
        let mut starts = self.starts.borrow_mut();
        // Stay just below the observed burst of 180 successful uploads.
        if starts.len() == 170 {
            let next = starts[0] + Duration::from_secs(60);
            if next > now {
                return Err(next);
            }
            starts.pop_front();
        }
        starts.push_back(now);
        Ok(())
    }

    async fn wait_for_turn(&self) {
        // A different upload may claim the slot or extend the cooldown while we sleep.
        while let Err(until) = self.reserve(Instant::now()) {
            sleep_until(until).await;
        }
    }
}

async fn fetch_artifact(
    client: &Octocrab,
    org: &str,
    repo: &str,
    artifact: WorkflowListArtifact,
) -> Result<bytes::Bytes> {
    println!("downloading artifact {}", artifact.name);

    let res = client
        .actions()
        .download_artifact(org, repo, artifact.id, ArchiveFormat::Zip)
        .await?;

    Ok(res)
}

/// Extract release distributions and return the inputs for install-only archives.
async fn extract_release_artifact(
    data: &[u8],
    dest_dir: &Path,
    release_version_range: &pep440_rs::VersionSpecifier,
) -> Result<Vec<PathBuf>> {
    // With compression-level 0, actions/upload-artifact streams stored members
    // with a data descriptor after each payload.
    let policy = DecodePolicy::default().allow_stored_data_descriptors(true);
    let mut archive = ZipArchive::open_with_policy(Cursor::new(data), policy).await?;
    let mut install_paths = vec![];

    for index in 0..archive.entries().len() {
        let name = archive.entries()[index].directory().path().to_owned();

        let Some((version, target)) = name
            .strip_prefix("cpython-")
            .filter(|s| !s.contains('/'))
            .and_then(|s| s.split_once('-'))
        else {
            println!("ignoring {name} not a cpython artifact");
            continue;
        };

        let python_version = pep440_rs::Version::from_str(version)?;
        if !release_version_range.contains(&python_version) {
            println!("{name} not in release version range {release_version_range}");
            continue;
        }

        // Iterate over `RELEASE_TRIPLES` in reverse-order to ensure that if any triple is a
        // substring of another, the longest match is used.
        let Some((release, suffix)) = RELEASE_TRIPLES.iter().rev().find_map(|(triple, release)| {
            let (_, suffix) = target.split_once(triple)?;
            Some((release, suffix.strip_prefix('-')?))
        }) else {
            println!("ignoring {name} does not match any registered release triples");
            continue;
        };

        let Some(suffix) = suffix.strip_suffix(".tar.zst") else {
            println!("ignoring {name} not a .tar.zst artifact");
            continue;
        };

        let Some((build_suffix, _)) = suffix
            .rsplit_once('-')
            .filter(|(_, timestamp)| timestamp.len() == "YYYYMMDDTHHMM".len())
        else {
            println!("ignoring {name} missing a build timestamp");
            continue;
        };

        if !release.suffixes(None).any(|suffix| build_suffix == suffix) {
            println!("ignoring {name} not a release artifact for triple");
            continue;
        }

        let Some(Member::File { mut payload, .. }) = archive.member(index).await? else {
            return Err(anyhow!("expected {name} to be a regular file"));
        };
        let mut buf = vec![];
        payload
            .read_to_end(&mut buf)
            .await
            .with_context(|| format!("failed to read {name}"))?;

        let dest_path = dest_dir.join(&name);
        std::fs::write(&dest_path, &buf)?;

        println!("prepared {name} for release");

        if build_suffix == release.install_only_suffix
            || build_suffix == release.freethreaded_install_only_suffix
        {
            install_paths.push(dest_path);
        }
    }

    Ok(install_paths)
}

enum UploadSource {
    Filename(PathBuf),
    Data(Bytes),
}

#[allow(clippy::too_many_arguments)]
async fn upload_release_artifact(
    client: &Client,
    retry_policy: &impl RetryPolicy,
    pacer: &UploadPacer,
    auth_token: String,
    release: &Release,
    filename: String,
    body: UploadSource,
    dry_run: bool,
) -> Result<()> {
    if release.assets.iter().any(|asset| asset.name == filename) {
        println!("release asset {filename} already present; skipping");
        return Ok(());
    }

    let mut url = Url::parse(&release.upload_url)?;
    let path = url.path().to_string();

    if let Some(path) = path.strip_suffix("%7B") {
        url.set_path(path);
    }

    url.query_pairs_mut().clear().append_pair("name", &filename);

    if dry_run {
        println!("would upload to {url}");
        return Ok(());
    }

    // Octocrab's high-level API for uploading release artifacts doesn't yet support streaming
    // bodies, and their low-level API isn't more helpful than using our own HTTP client.
    //
    // Because we are streaming the body, we can't use the standard retry middleware for reqwest
    // (see e.g. https://github.com/seanmonstar/reqwest/issues/2416), so we have to recreate the
    // request on each retry and handle the retry logic ourself. This logic is inspired by
    // uv/crates/uv-publish/src/lib.rs (which has the same problem), which in turn is inspired by
    // reqwest-middleware/reqwest-retry/src/middleware.rs.
    //
    // (While Octocrab's API would work fine for the non-streaming case, we just use this function
    // for both cases so that we can make a homogeneous Vec<impl Future> later in the file.)

    let mut retries = UploadRetries::default();
    let mut n_past_retries = 0;
    let start_time = SystemTime::now();
    loop {
        let request = client
            .put(url.clone())
            .timeout(Duration::from_secs(60))
            .header("Authorization", format!("Bearer {auth_token}"))
            .header("Content-Type", "application/octet-stream");
        let request = match body {
            UploadSource::Filename(ref path) => {
                let file = tokio::fs::File::open(&path).await?;
                let len = file.metadata().await?.len();
                request.header("Content-Length", len).body(file)
            }
            UploadSource::Data(ref bytes) => request
                .header("Content-Length", bytes.len())
                .body(bytes.clone()),
        };
        pacer.wait_for_turn().await;
        println!("uploading to {url}");
        let error = match request.send().await {
            Ok(response) if response.status().is_success() => return Ok(()),
            Ok(response) => {
                let status = response.status();
                let headers = response.headers().clone();
                let body = response
                    .text()
                    .await
                    .unwrap_or_else(|e| format!("error reading body: {e}"));
                let error =
                    anyhow!("HTTP {status} uploading {filename}: {body:?}, headers: {headers:?}");
                if !retries.retry_response(pacer, status, &headers, &body) {
                    return Err(error);
                }
                error
            }
            Err(error) => {
                let error = reqwest_middleware::Error::from(error);
                if default_on_request_failure(&error) != Some(Retryable::Transient) {
                    return Err(error.into());
                }
                error.into()
            }
        };

        let RetryDecision::Retry { execute_after } =
            retry_policy.should_retry(start_time, n_past_retries)
        else {
            return Err(error);
        };
        eprintln!("retrying upload after {error}");
        let duration = execute_after
            .duration_since(SystemTime::now())
            .unwrap_or_default();
        tokio::time::sleep(duration).await;
        n_past_retries += 1;
    }
}

fn new_github_client(args: &ArgMatches) -> Result<(Octocrab, String)> {
    let token = args
        .get_one::<String>("token")
        .expect("token should be specified")
        .to_string();
    let github_uri = args.get_one::<String>("github-uri");

    let mut builder = OctocrabBuilder::new().personal_token(token.clone());
    if let Some(github_uri) = github_uri {
        builder = builder.base_uri(github_uri.clone())?;
    }
    Ok((builder.build()?, token))
}

async fn get_draft_release_by_tag(
    client: &Octocrab,
    organization: &str,
    repo: &str,
    tag: &str,
) -> Result<Release> {
    let mut page = client
        .repos(organization, repo)
        .releases()
        .list()
        .per_page(1)
        .send()
        .await?;

    let release = loop {
        if let Some(release) = page
            .take_items()
            .into_iter()
            .find(|release| release.tag_name == tag)
        {
            break Some(release);
        }

        page = match client.get_page::<Release>(&page.next).await? {
            Some(page) => page,
            None => break None,
        };
    };

    let release = release.ok_or_else(|| anyhow!("release {tag} does not exist"))?;

    if !release.draft {
        return Err(anyhow!("release {tag} exists but is not a draft"));
    }

    Ok(release)
}

pub async fn command_fetch_release_distributions(args: &ArgMatches) -> Result<()> {
    let dest_dir = args
        .get_one::<PathBuf>("dest")
        .expect("dest directory should be set");
    let org = args
        .get_one::<String>("organization")
        .expect("organization should be set");
    let repo = args.get_one::<String>("repo").expect("repo should be set");

    let (client, _) = new_github_client(args)?;

    let release_version_range = pep440_rs::VersionSpecifier::from_str(">=3.11")?;

    let workflows = client.workflows(org, repo);

    let mut workflow_names = HashMap::new();

    let workflow_ids = workflows
        .list()
        .send()
        .await?
        .into_iter()
        .filter_map(|wf| {
            if matches!(
                wf.path.as_str(),
                ".github/workflows/macos.yml"
                    | ".github/workflows/linux.yml"
                    | ".github/workflows/windows.yml"
            ) {
                workflow_names.insert(wf.id, wf.name);

                Some(wf.id)
            } else {
                None
            }
        })
        .collect::<Vec<_>>();

    if workflow_ids.is_empty() {
        return Err(anyhow!(
            "failed to find any workflows; this should not happen"
        ));
    }

    let mut runs: Vec<octocrab::models::workflows::Run> = vec![];

    for workflow_id in workflow_ids {
        let commit = args
            .get_one::<String>("commit")
            .expect("commit should be defined");
        let workflow_name = workflow_names
            .get(&workflow_id)
            .expect("should have workflow name");

        runs.push(
            workflows
                .list_runs(format!("{workflow_id}"))
                .event("push")
                .status("success")
                .head_sha(commit)
                .send()
                .await?
                .into_iter()
                .find(|run| {
                    run.head_sha.as_str() == commit
                })
                .ok_or_else(|| {
                    anyhow!(
                        "could not find workflow run for commit {commit} for workflow {workflow_name}",
                    )
                })?,
        );
    }

    let mut fs = vec![];

    for run in runs {
        let page = client
            .actions()
            .list_workflow_run_artifacts(org, repo, run.id)
            .send()
            .await?;

        let artifacts = client
            .all_pages::<octocrab::models::workflows::WorkflowListArtifact>(
                page.value.expect("untagged request should have page"),
            )
            .await?;

        for artifact in artifacts {
            if matches!(artifact.name.as_str(), "pythonbuild" | "toolchain")
                || artifact.name.contains("install-only")
                || artifact.name.contains("dockerbuild")
                || artifact.name.contains("crate-")
                || artifact.name.contains("image-")
            {
                continue;
            }

            fs.push(fetch_artifact(&client, org, repo, artifact));
        }
    }

    let mut buffered = futures::stream::iter(fs).buffer_unordered(24);

    let mut install_paths = vec![];

    while let Some(res) = buffered.next().await {
        let data = res?;
        install_paths
            .extend(extract_release_artifact(&data, dest_dir, &release_version_range).await?);
    }

    let llvm_dir = bootstrap_llvm().await?;

    install_paths
        .par_iter()
        .try_for_each(|path| -> Result<()> {
            // Create the `install_only` archive.
            println!(
                "producing install_only archive from {}",
                path.file_name()
                    .expect("should have file name")
                    .to_string_lossy()
            );

            let dest_path = produce_install_only(path)?;

            println!(
                "prepared {} for release",
                dest_path
                    .file_name()
                    .expect("should have file name")
                    .to_string_lossy()
            );

            // Create the `install_only_stripped` archive.
            println!(
                "producing install_only_stripped archive from {}",
                dest_path
                    .file_name()
                    .expect("should have file name")
                    .to_string_lossy()
            );

            let dest_path = produce_install_only_stripped(&dest_path, &llvm_dir)?;

            println!(
                "prepared {} for release",
                dest_path
                    .file_name()
                    .expect("should have file name")
                    .to_string_lossy()
            );

            Ok(())
        })?;

    Ok(())
}

pub async fn command_upload_release_distributions(args: &ArgMatches) -> Result<()> {
    let dist_dir = args
        .get_one::<PathBuf>("dist")
        .expect("dist should be specified");
    let datetime = args
        .get_one::<String>("datetime")
        .expect("datetime should be specified");
    let tag = args
        .get_one::<String>("tag")
        .expect("tag should be specified");
    let ignore_missing = args.get_flag("ignore_missing");
    let organization = args
        .get_one::<String>("organization")
        .expect("organization should be specified");
    let repo = args
        .get_one::<String>("repo")
        .expect("repo should be specified");
    let dry_run = args.get_flag("dry_run");

    let mut filenames = std::fs::read_dir(dist_dir)?
        .map(|x| {
            let path = x?.path();
            let filename = path
                .file_name()
                .ok_or_else(|| anyhow!("unable to resolve file name"))?;

            Ok(filename.to_string_lossy().to_string())
        })
        .collect::<Result<Vec<_>>>()?;
    filenames.sort();

    let filenames = filenames
        .into_iter()
        .filter(|x| x.contains(datetime) && x.starts_with("cpython-"))
        .collect::<BTreeSet<_>>();

    let wanted_filenames = build_wanted_filenames(&filenames, datetime, tag)?;

    let missing = wanted_filenames
        .keys()
        .filter(|x| !filenames.contains(*x))
        .collect::<Vec<_>>();

    for f in &missing {
        println!("missing release artifact: {f}");
    }
    if missing.is_empty() {
        println!("found all {} release artifacts", wanted_filenames.len());
    } else if !ignore_missing {
        return Err(anyhow!("missing {} release artifacts", missing.len()));
    }

    let mut digests = BTreeMap::new();

    for (source, dest) in &wanted_filenames {
        if !filenames.contains(source) {
            continue;
        }

        let local_filename = dist_dir.join(source);

        // Compute digests in a separate pass so we can always materialize
        // SHA256SUMS locally before any GitHub interaction, including in dry-run
        // mode. This also avoids trying to reuse the streamed upload body for hashing.
        let digest = {
            let file = tokio::fs::File::open(local_filename).await?;
            let mut stream = tokio_util::io::ReaderStream::with_capacity(file, 1048576);
            let mut hasher = Sha256::new();
            while let Some(chunk) = stream.next().await {
                hasher.update(&chunk?);
            }
            hex::encode(hasher.finalize())
        };
        digests.insert(dest.clone(), digest);
    }

    let shasums = digests
        .iter()
        .map(|(filename, digest)| format!("{digest}  {filename}\n"))
        .collect::<Vec<_>>()
        .join("");

    std::fs::write(dist_dir.join("SHA256SUMS"), shasums.as_bytes())?;

    if dry_run {
        println!("wrote local SHA256SUMS; skipping GitHub upload and verification");
        return Ok(());
    }

    let (client, token) = new_github_client(args)?;
    let release = get_draft_release_by_tag(&client, organization, repo, tag).await?;

    let retry_policy = ExponentialBackoff::builder().build_with_max_retries(5);
    let raw_client = Client::new();
    let pacer = UploadPacer::default();

    {
        let mut fs = vec![];

        for (source, dest) in &wanted_filenames {
            if !filenames.contains(source) {
                continue;
            }

            let local_filename = dist_dir.join(source);
            fs.push(upload_release_artifact(
                &raw_client,
                &retry_policy,
                &pacer,
                token.clone(),
                &release,
                dest.clone(),
                UploadSource::Filename(local_filename),
                dry_run,
            ));
        }

        let mut buffered = futures::stream::iter(fs).buffer_unordered(16);

        while let Some(res) = buffered.next().await {
            res?;
        }
    }

    upload_release_artifact(
        &raw_client,
        &retry_policy,
        &pacer,
        token.clone(),
        &release,
        "SHA256SUMS".to_string(),
        UploadSource::Data(Bytes::copy_from_slice(shasums.as_bytes())),
        dry_run,
    )
    .await?;

    // Check that content wasn't munged as part of uploading. This once happened
    // and created a busted release. Never again.
    let release = get_draft_release_by_tag(&client, organization, repo, tag)
        .await
        .with_context(|| format!("could not find draft release {tag}; this should not happen"))?;
    let shasums_asset = release
        .assets
        .into_iter()
        .find(|x| x.name == "SHA256SUMS")
        .ok_or_else(|| anyhow!("unable to find SHA256SUMs release asset"))?;

    let mut stream = client
        .repos(organization, repo)
        .release_assets()
        .stream(shasums_asset.id.into_inner())
        .await?;

    let mut asset_bytes = Vec::<u8>::new();

    while let Some(chunk) = stream.next().await {
        asset_bytes.extend(chunk?.as_ref());
    }

    if shasums.as_bytes() != asset_bytes {
        return Err(anyhow!("SHA256SUM content mismatch; release might be bad!"));
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rolling_window_and_cooldown() {
        let pacer = UploadPacer::default();
        let start = Instant::now();
        let at = |seconds| start + Duration::from_secs(seconds);
        for i in 0..170 {
            pacer.reserve(at(i / 16)).unwrap();
        }
        pacer.pause_until(at(30));
        assert_eq!(pacer.reserve(at(31)), Err(at(60)));
        // Only the first 16 slots reopen at 60 seconds.
        for _ in 0..16 {
            pacer.reserve(at(60)).unwrap();
        }
        assert_eq!(pacer.reserve(at(60)), Err(at(61)));
        pacer.pause_until(at(100));
        pacer.pause_until(at(70));
        assert_eq!(pacer.reserve(at(61)), Err(at(100)));
        pacer.reserve(at(100)).unwrap();
    }

    #[test]
    fn ambiguous_403_gets_one_retry() {
        let pacer = UploadPacer::default();
        let mut retries = UploadRetries::default();
        let headers = HeaderMap::new();
        let mut retry =
            |body| retries.retry_response(&pacer, StatusCode::FORBIDDEN, &headers, body);
        assert!(!retry("Resource not accessible by integration"));
        assert!(!retry("Permission denied"));
        assert!(pacer.cooldown.get().is_none());
        assert!(retry("Please wait a few minutes before you try again."));
        let deadline = pacer.cooldown.get().unwrap();
        assert!(!retry(""));
        assert_eq!(pacer.cooldown.get(), Some(deadline));
    }

    #[test]
    fn concurrent_uploads_recheck_the_shared_cooldown() {
        tokio::runtime::Builder::new_current_thread()
            .enable_time()
            .start_paused(true)
            .build()
            .unwrap()
            .block_on(async {
                let pacer = UploadPacer::default();
                let start = Instant::now();
                let mut retries = UploadRetries::default();
                let headers = HeaderMap::new();
                let mut retry =
                    |status, body| retries.retry_response(&pacer, status, &headers, body);
                let limited = "You have exceeded a secondary rate limit.";
                let at = |seconds| start + Duration::from_secs(seconds);

                for _ in 0..4 {
                    assert!(retry(StatusCode::REQUEST_TIMEOUT, ""));
                }
                assert!(pacer.cooldown.get().is_none());
                assert!(retry(StatusCode::FORBIDDEN, limited));
                assert_eq!(pacer.cooldown.get(), Some(at(60)));

                let upload = || async {
                    pacer.wait_for_turn().await;
                    start.elapsed()
                };
                let extend = async {
                    // Another in-flight upload extends the pause while both callers sleep.
                    tokio::time::sleep(Duration::from_secs(10)).await;
                    let mut headers = HeaderMap::new();
                    headers.insert("retry-after", "80".parse().unwrap());
                    let mut other = UploadRetries::default();
                    let status = StatusCode::TOO_MANY_REQUESTS;
                    assert!(other.retry_response(&pacer, status, &headers, ""));
                };
                let (first, next, ()) = futures::join!(upload(), upload(), extend);
                assert_eq!(first, Duration::from_secs(90));
                assert_eq!(next, first);

                // Only the earlier rate limit on this file should double its fallback.
                assert!(retry(StatusCode::TOO_MANY_REQUESTS, ""));
                assert_eq!(pacer.cooldown.get(), Some(at(90 + 120)));
            });
    }
}
