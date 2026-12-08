use hbb_common::{anyhow::bail, ResultType};
use serde_derive::Deserialize;

#[derive(Debug, PartialEq)]
pub(super) enum AppPolicy {
    All,
    Exclude(Vec<String>),
    Include(Vec<String>),
}

// An absent/empty value and bare arrays are readable by the first release.
// A versioned object keeps mode and identifiers together in one config write.
#[derive(Deserialize)]
#[serde(untagged)]
enum Stored {
    Exclude(Vec<String>),
    Selection(Selection),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Selection {
    v: u32,
    mode: String,
    apps: Vec<String>,
}

impl AppPolicy {
    pub(super) fn parse(setting: &str, valid_id: impl Fn(&str) -> bool) -> ResultType<Self> {
        if setting.is_empty() {
            return Ok(Self::All);
        }
        let (include, apps) = match serde_json::from_str::<Stored>(setting)? {
            Stored::Exclude(apps) => (false, apps),
            Stored::Selection(Selection { v: 2, mode, apps }) if mode == "include" => (true, apps),
            Stored::Selection(_) => bail!("Unsupported application audio policy version or mode"),
        };
        if apps.iter().any(|id| !valid_id(id)) {
            bail!("Invalid application identifier in the audio policy");
        }
        Ok(if include {
            Self::Include(apps)
        } else if apps.is_empty() {
            Self::All
        } else {
            Self::Exclude(apps)
        })
    }
}

#[cfg(test)]
mod tests {
    use super::AppPolicy;

    #[test]
    fn legacy_and_versioned_modes_have_distinct_empty_semantics() {
        let parse = |value| AppPolicy::parse(value, |id| !id.is_empty()).unwrap();
        assert_eq!(parse(""), AppPolicy::All);
        assert_eq!(parse("[]"), AppPolicy::All);
        assert_eq!(parse(r#"["chat.exe"]"#), AppPolicy::Exclude(vec!["chat.exe".into()]));
        assert_eq!(parse(r#"{"v":2,"mode":"include","apps":[]}"#), AppPolicy::Include(vec![]));
        assert_eq!(
            parse(r#"{"mode":"include","apps":["game"],"v":2}"#),
            AppPolicy::Include(vec!["game".into()])
        );
    }

    #[test]
    fn unknown_malformed_and_invalid_rules_never_become_all() {
        for value in [
            " ", "null", "{}", "[1]", r#"[""]"#,
            r#"{"v":3,"mode":"include","apps":[]}"#,
            r#"{"v":2,"mode":"wrong","apps":[]}"#,
            r#"{"v":2,"mode":"include","apps":[],"invalid":true}"#,
        ] {
            assert!(AppPolicy::parse(value, |id| !id.is_empty()).is_err(), "{value}");
        }
    }
}
