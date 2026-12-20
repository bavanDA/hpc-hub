//! macOS: HPC Hub's menu in the Mac's own menu bar (HPC Hub, File, Edit, View, Go, Window, Help). The page sends the
//! whole menu (app/src/components/app/menu/commands.ts macMenu: names from the words file, keys, grey items, ticks) each
//! time it changes, and this builds it with tauri::menu. A click sends the command's name back to the page ("app-menu"),
//! which runs the same code as its keys. Undo, Copy, Hide, Minimize, Enter Full Screen and the like are the Mac's own
//! items, named by macOS. Windows and Linux draw the menu in the page (the ☰ button), so there this does nothing.

use serde::Deserialize;
use tauri::menu::{CheckMenuItem, IsMenuItem, Menu, MenuItem, MenuItemKind, PredefinedMenuItem, Submenu};
use tauri::{AppHandle, Emitter, Manager, Runtime};

/// One item of the menu, as the page sends it.
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum Item {
    Command {
        id: String,
        text: String,
        #[serde(default)]
        accel: Option<String>,
        #[serde(default = "yes")]
        enabled: bool,
        #[serde(default)]
        checked: Option<bool>,
    },
    Native {
        native: Native,
    },
    Separator,
    Submenu {
        text: String,
        #[serde(default)]
        role: Option<Role>,
        items: Vec<Item>,
    },
}

fn yes() -> bool {
    true
}

/// The Mac's own items.
#[derive(Debug, Clone, Copy, PartialEq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Native {
    Services,
    Hide,
    HideOthers,
    ShowAll,
    Undo,
    Redo,
    Cut,
    Copy,
    Paste,
    SelectAll,
    CloseWindow,
    Minimize,
    Zoom,
    Fullscreen,
    BringAllToFront,
}

/// The Window menu (macOS lists the windows in it) and the Help menu (macOS adds its search box).
#[derive(Debug, Clone, Copy, PartialEq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Role {
    Window,
    Help,
}

/// Every command's id in the menu, in order.
#[cfg(test)]
fn command_ids(items: &[Item]) -> Vec<String> {
    items
        .iter()
        .flat_map(|i| match i {
            Item::Command { id, .. } => vec![id.clone()],
            Item::Submenu { items, .. } => command_ids(items),
            _ => vec![],
        })
        .collect()
}

fn native<R: Runtime, M: Manager<R>>(app: &M, n: Native) -> tauri::Result<PredefinedMenuItem<R>> {
    match n {
        Native::Services => PredefinedMenuItem::services(app, None),
        Native::Hide => PredefinedMenuItem::hide(app, None),
        Native::HideOthers => PredefinedMenuItem::hide_others(app, None),
        Native::ShowAll => PredefinedMenuItem::show_all(app, None),
        Native::Undo => PredefinedMenuItem::undo(app, None),
        Native::Redo => PredefinedMenuItem::redo(app, None),
        Native::Cut => PredefinedMenuItem::cut(app, None),
        Native::Copy => PredefinedMenuItem::copy(app, None),
        Native::Paste => PredefinedMenuItem::paste(app, None),
        Native::SelectAll => PredefinedMenuItem::select_all(app, None),
        Native::CloseWindow => PredefinedMenuItem::close_window(app, None),
        Native::Minimize => PredefinedMenuItem::minimize(app, None),
        Native::Zoom => PredefinedMenuItem::maximize(app, None),
        Native::Fullscreen => PredefinedMenuItem::fullscreen(app, None),
        Native::BringAllToFront => PredefinedMenuItem::bring_all_to_front(app, None),
    }
}

/// One item. A key the menu can't read leaves the item without it rather than the whole menu missing.
fn item<R: Runtime, M: Manager<R>>(app: &M, i: &Item) -> tauri::Result<MenuItemKind<R>> {
    Ok(match i {
        Item::Command {
            id,
            text,
            accel,
            enabled,
            checked: Some(on),
        } => MenuItemKind::Check(
            CheckMenuItem::with_id(app, id.as_str(), text, *enabled, *on, accel.as_deref())
                .or_else(|_| CheckMenuItem::with_id(app, id.as_str(), text, *enabled, *on, None::<&str>))?,
        ),
        Item::Command {
            id,
            text,
            accel,
            enabled,
            checked: None,
        } => MenuItemKind::MenuItem(
            MenuItem::with_id(app, id.as_str(), text, *enabled, accel.as_deref())
                .or_else(|_| MenuItem::with_id(app, id.as_str(), text, *enabled, None::<&str>))?,
        ),
        Item::Native { native: n } => MenuItemKind::Predefined(native(app, *n)?),
        Item::Separator => MenuItemKind::Predefined(PredefinedMenuItem::separator(app)?),
        Item::Submenu { text, role, items } => {
            let sub = Submenu::new(app, text, true)?;
            for child in items {
                sub.append(&item(app, child)? as &dyn IsMenuItem<R>)?;
            }
            #[cfg(target_os = "macos")]
            match role {
                Some(Role::Window) => sub.set_as_windows_menu_for_nsapp()?,
                Some(Role::Help) => sub.set_as_help_menu_for_nsapp()?,
                None => {}
            }
            #[cfg(not(target_os = "macos"))]
            let _ = role; // quiet: not a Result; the role is the Mac's only
            MenuItemKind::Submenu(sub)
        }
    })
}

/// The menu bar from the page's items.
pub fn build<R: Runtime, M: Manager<R>>(app: &M, items: &[Item]) -> tauri::Result<Menu<R>> {
    let menu = Menu::new(app)?;
    for i in items {
        menu.append(&item(app, i)? as &dyn IsMenuItem<R>)?;
    }
    Ok(menu)
}

/// The page's menu, put in the Mac's menu bar. Nothing on Windows and Linux (the page draws its own there).
#[tauri::command]
pub fn set_app_menu(webview: tauri::Webview, app: AppHandle, menu: Vec<Item>) -> Result<(), String> {
    crate::ipc::main_window(&webview)?;
    if !cfg!(target_os = "macos") {
        return Ok(());
    }
    let built = build(&app, &menu).map_err(|e| e.to_string())?;
    app.set_menu(built).map_err(|e| e.to_string())?;
    Ok(())
}

/// A click on one of the page's items: its command's name goes to the page.
pub fn clicked<R: Runtime>(app: &AppHandle<R>, id: &str) {
    if let Err(e) = app.emit_to("main", "app-menu", id) {
        crate::applog::note(&format!("the menu's {id} couldn't reach the page: {e}"));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // the shape commands.ts macMenu sends (a made-up, shortened menu)
    const SENT: &str = r#"[
      {"kind":"submenu","text":"HPC Hub","items":[
        {"kind":"command","id":"help.about","text":"About HPC Hub","enabled":true},
        {"kind":"separator"},
        {"kind":"native","native":"services"},
        {"kind":"native","native":"hide_others"},
        {"kind":"command","id":"app.quit","text":"Quit HPC Hub","accel":"CmdOrCtrl+Q","enabled":true}]},
      {"kind":"submenu","text":"View","items":[
        {"kind":"command","id":"view.monitorBar","text":"Monitoring Bar","enabled":true,"checked":false},
        {"kind":"submenu","text":"Theme","items":[
          {"kind":"command","id":"view.theme.dark","text":"Dark","enabled":true,"checked":true}]},
        {"kind":"native","native":"fullscreen"}]},
      {"kind":"submenu","text":"Window","role":"window","items":[{"kind":"native","native":"bring_all_to_front"}]},
      {"kind":"submenu","text":"Help","role":"help","items":[
        {"kind":"command","id":"go.file","text":"Go to File…","accel":"CmdOrCtrl+P","enabled":false}]}
    ]"#;

    #[test]
    fn reads_the_menu_the_page_sends() {
        let items: Vec<Item> = serde_json::from_str(SENT).unwrap();
        assert_eq!(items.len(), 4);
        assert_eq!(
            command_ids(&items),
            [
                "help.about",
                "app.quit",
                "view.monitorBar",
                "view.theme.dark",
                "go.file"
            ]
        );
        let Item::Submenu { role, .. } = &items[2] else {
            panic!("Window is a menu")
        };
        assert_eq!(*role, Some(Role::Window));
        let Item::Submenu { items: help, .. } = &items[3] else {
            panic!("Help is a menu")
        };
        assert_eq!(
            help[0],
            Item::Command {
                id: "go.file".into(),
                text: "Go to File…".into(),
                accel: Some("CmdOrCtrl+P".into()),
                enabled: false,
                checked: None
            }
        );
    }

    #[test]
    fn an_item_with_no_enabled_is_enabled_and_no_checked_has_no_tick() {
        let i: Item = serde_json::from_str(r#"{"kind":"command","id":"help.docs","text":"HPC Hub Help"}"#).unwrap();
        assert_eq!(
            i,
            Item::Command {
                id: "help.docs".into(),
                text: "HPC Hub Help".into(),
                accel: None,
                enabled: true,
                checked: None
            }
        );
    }

    #[test]
    fn an_unknown_native_item_is_refused() {
        assert!(serde_json::from_str::<Item>(r#"{"kind":"native","native":"format_disk"}"#).is_err());
    }
}
