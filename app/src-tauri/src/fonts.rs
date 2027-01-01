//! Linux AppImage: no COLRv1 emoji fonts in the window. The WebKit the AppImage brings aborts while drawing some
//! COLRv1 color glyphs (Skia's colrv1_configure_skpaint: "Assertion '__n < this->size()' failed"), and the whole
//! window goes with it (2026-11-22, the owner's Fedora 44 laptop, whose only color emoji font is Noto-COLRv1.ttf).
//! The AppImage uses the system's fontconfig, so a small config that includes the usual one and rejects those font
//! files keeps them out; emoji then come from the system's other emoji fonts. Set HPC_HUB_COLOR_EMOJI=1 to keep them.

use std::path::{Path, PathBuf};

use crate::testapp::folder;

/// Font files left out: COLRv1 builds name themselves so (Fedora's Noto-COLRv1.ttf, Noto-COLRv1-noflags.ttf).
pub const REJECT: &str = "*COLRv1*";
const SYSTEM: &str = "/etc/fonts/fonts.conf";
const FOLDERS: [&str; 2] = ["hpc-hub", "hpc-hub-dev"]; // HPC Hub's and HPC Hub Dev's (testapp::folder)

fn xml(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}

/// The config: everything the base config says, without the COLRv1 files.
pub fn config(base: &str) -> String {
    format!(
        "<?xml version=\"1.0\"?>\n<!DOCTYPE fontconfig SYSTEM \"urn:fontconfig:fonts.dtd\">\n<fontconfig>\n  \
             <include ignore_missing=\"no\">{}</include>\n  \
             <selectfont><rejectfont><glob>{REJECT}</glob></rejectfont></selectfont>\n</fontconfig>\n",
        xml(base)
    )
}

/// Where the config goes and what it says; None when nothing should change: not an AppImage, you asked to keep
/// the fonts, or the base config isn't there (fontconfig would then find no fonts at all).
pub fn plan(
    appimage: bool,
    keep: bool,
    current: Option<&str>,
    cache: &Path,
    exists: impl Fn(&Path) -> bool,
) -> Option<(PathBuf, String)> {
    if !appimage || keep {
        return None;
    }
    let ours = cache.join(folder(false)).join("fonts.conf");
    let theirs = |c: &str| FOLDERS.iter().any(|f| Path::new(c) == cache.join(f).join("fonts.conf"));
    let base = current.filter(|c| !c.is_empty()).unwrap_or(SYSTEM);
    if Path::new(base) == ours {
        return None; // never include itself (a second start from this one)
    }
    let base = if theirs(base) { SYSTEM } else { base }; // started from the other app: two that include each other
    if !exists(Path::new(base)) {
        return None;
    }
    Some((ours, config(base)))
}

/// Before any thread starts: writes the config and points FONTCONFIG_FILE at it. Nothing on failure.
#[cfg(target_os = "linux")]
pub fn avoid_colrv1() {
    let env = |k: &str| std::env::var(k).ok();
    let Some(cache) = env("XDG_CACHE_HOME")
        .filter(|c| !c.is_empty())
        .map(PathBuf::from)
        .or_else(|| env("HOME").map(|h| Path::new(&h).join(".cache")))
    else {
        return;
    };
    let current = env("FONTCONFIG_FILE");
    let Some((file, text)) = plan(
        env("APPIMAGE").is_some(),
        env("HPC_HUB_COLOR_EMOJI").is_some(),
        current.as_deref(),
        &cache,
        |p| p.is_file(),
    ) else {
        return;
    };
    let same = std::fs::read_to_string(&file).map(|t| t == text).unwrap_or(false);
    if !same {
        let written = file
            .parent()
            .map(std::fs::create_dir_all)
            .transpose()
            .and_then(|_| std::fs::write(&file, text));
        if let Err(e) = written {
            // the window then may abort on a color emoji (see the top): the log says why
            crate::applog::note(&format!(
                "the font config without COLRv1 emoji couldn't be written: {e}"
            ));
            return;
        }
    }
    // SAFETY: called first thing in main, before any other thread exists
    unsafe { std::env::set_var("FONTCONFIG_FILE", &file) };
}

#[cfg(test)]
mod tests {
    use super::*;

    const CACHE: &str = "/home/jdoe/.cache";

    fn yes(_: &Path) -> bool {
        true
    }

    #[test]
    fn an_appimage_gets_a_config_without_colrv1_fonts() {
        let (file, text) = plan(true, false, None, Path::new(CACHE), yes).unwrap();
        assert_eq!(file, Path::new(CACHE).join(folder(false)).join("fonts.conf"));
        assert!(text.contains("<include ignore_missing=\"no\">/etc/fonts/fonts.conf</include>"));
        assert!(text.contains("<rejectfont><glob>*COLRv1*</glob></rejectfont>"));
    }

    #[test]
    fn the_reject_pattern_matches_fedoras_emoji_files_only() {
        let glob = |name: &str| name.contains(REJECT.trim_matches('*'));
        assert!(glob("/usr/share/fonts/google-noto-color-emoji-fonts/Noto-COLRv1.ttf"));
        assert!(glob(
            "/usr/share/fonts/google-noto-color-emoji-fonts/Noto-COLRv1-noflags.ttf"
        ));
        assert!(!glob("/usr/share/fonts/noto-emoji/NotoColorEmoji.ttf")); // the bitmap build other systems ship
        assert!(!glob("/usr/share/fonts/google-noto-emoji-fonts/NotoEmoji-Regular.ttf"));
    }

    #[test]
    fn your_own_fontconfig_file_is_kept_inside_it() {
        let (_, text) = plan(
            true,
            false,
            Some("/home/jdoe/my fonts & more.conf"),
            Path::new(CACHE),
            yes,
        )
        .unwrap();
        assert!(text.contains("<include ignore_missing=\"no\">/home/jdoe/my fonts &amp; more.conf</include>"));
    }

    #[test]
    fn nothing_changes_outside_an_appimage_or_when_you_keep_the_fonts() {
        assert!(plan(false, false, None, Path::new(CACHE), yes).is_none()); // .deb / .rpm: the system's WebKit
        assert!(plan(true, true, None, Path::new(CACHE), yes).is_none()); // HPC_HUB_COLOR_EMOJI=1
    }

    #[test]
    fn never_without_a_base_config_and_never_including_itself() {
        assert!(plan(true, false, None, Path::new(CACHE), |_| false).is_none());
        let ours = format!("{CACHE}/{}/fonts.conf", folder(false));
        assert!(plan(true, false, Some(&ours), Path::new(CACHE), yes).is_none());
    }

    #[test]
    fn never_includes_the_other_apps_file() {
        assert!(FOLDERS.contains(&folder(false)));
        let other = FOLDERS.iter().find(|f| **f != folder(false)).unwrap();
        let theirs = format!("{CACHE}/{other}/fonts.conf");
        let (file, text) = plan(true, false, Some(&theirs), Path::new(CACHE), yes).unwrap();
        assert_eq!(file, Path::new(CACHE).join(folder(false)).join("fonts.conf"));
        assert!(text.contains(SYSTEM) && !text.contains(&theirs));
    }

    #[test]
    fn main_sets_it_up_before_anything_else() {
        let main = include_str!("main.rs");
        let body = &main[main.find("fn main()").unwrap()..];
        assert!(body.find("fonts::avoid_colrv1()").unwrap() < body.find("hpc_hub_lib::run()").unwrap());
    }
}

/// Property test (proptest, fixed seed): the base config's path goes into fonts.conf as one escaped text, whatever
/// it holds (FONTCONFIG_FILE is the person's own setting), and reads back as that path.
#[cfg(test)]
mod props {
    use proptest::prelude::*;
    use proptest::test_runner::RngSeed;

    use super::config;

    fn settings(seed: u64) -> ProptestConfig {
        ProptestConfig {
            cases: 512,
            rng_seed: RngSeed::Fixed(seed),
            failure_persistence: None,
            ..ProptestConfig::default()
        }
    }

    proptest! {
        #![proptest_config(settings(2501))]

        #[test]
        fn any_base_path_is_one_text_that_reads_back(base in "([ -~é中]|&lt;|&amp;){0,60}") {
            let conf = config(&base);
            let open = "<include ignore_missing=\"no\">";
            let start = conf.find(open).unwrap() + open.len();
            let end = start + conf[start..].find("</include>").unwrap();
            let text = &conf[start..end];
            prop_assert!(!text.contains('<') && !text.contains('>'), "{}", text);
            let entity = |p: &&str| ["amp;", "lt;", "gt;", "quot;"].iter().any(|e| p.starts_with(e));
            prop_assert!(text.split('&').skip(1).all(|p| entity(&p)), "{}", text); // each & starts an entity
            let back = text.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", "\"").replace("&amp;", "&");
            prop_assert_eq!(back, base);
            prop_assert_eq!(conf.matches("<include").count(), 1);
            prop_assert_eq!(conf.matches("<rejectfont>").count(), 1);
        }
    }
}
