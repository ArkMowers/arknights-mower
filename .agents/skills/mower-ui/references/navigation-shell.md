# Navigation Shell

## Add a destination

Use a route for a destination users need to reopen or bookmark. A filter that changes the current results belongs with those results. A new task or settings category follows the [catalog procedure](configuration-pages.md#ownership-and-entries).

1. Add the page to [routes.js](../../../../ui/src/routes.js), [frontend-routes.json](../../../../ui/public/frontend-routes.json) and [navigation.js](../../../../ui/src/navigation.js). Preserve old addresses with redirects. Define the section, label, icon, fixed footer or mobile placement in `navigation.js` once. `AppSidebar`, the mobile drawer and `MobileTabBar` share it.
2. Derive selection from the router. Use `exactActiveClass` and `aria-current="page"` for exact destinations. For `activeOnSubpages` use a distinct `activeClass` so a matching shortcut can take precedence. Check the route with and without a visible [settings shortcut](../../../../docs/subsystems/web-access.md#settings-shortcuts).
3. Use `tabGroup` when a direct mobile destination should remain selected on related routes. A tab with `items` opens a page picker. Check a direct link, a related route and an unknown address against the [mobile navigation rules](../../../../docs/subsystems/web-access.md#mobile-navigation).

## Sidebar and title bar

The [Arknights Mower Web Access subsystem description](../../../../docs/subsystems/web-access.md#sidebar-layout-and-editing) defines fixed and scrolling areas, editing, drag gestures and input methods. Keep [sidebar preferences](../../../../docs/subsystems/web-access.md#sidebar-preferences) in `composables/sidebarPreferences.js` and editing in `SidebarEditor`. Check the expanded navigation, icon rail, hidden sidebar and mobile drawer separately.

| Surface | Design constraints |
| --- | --- |
| Sidebar | Align the brand, [version badges](../../../../docs/subsystems/web-access.md#sidebar-version-badges) and group headings. Preserve the 20px navigation icons and centered 22px icons in the 64px rail. Keep overflow hints at the scrolling edges. |
| [AppMenuBar](../../../../ui/src/components/AppMenuBar.vue) | Use the same [actions](../../../../docs/subsystems/web-access.md#shared-app-menus) in both menu presentations. Keep 视图 between 档案 and 帮助. Use 12px menu type, 22px triggers and 32px ordinary dropdown options. |
| [WindowTitlebar](../../../../ui/src/components/WindowTitlebar.vue) | Center menu and identity text on a 22px line within the 36px title bar. Keep the 14px sidebar icon separate from the 46 × 36px HTML window controls. Preserve close feedback and native control space. |

[Desktop Window](../../../../docs/subsystems/desktop-window.md#native-input-ownership) defines platform input handling. For version changes, check `SoftwareVersionPreference`, `SoftwareVersionBadge`, `SidebarBrand` and `utils/versionBadges.js` against [installed resource metadata](../../../../docs/subsystems/resource-update.md#installed-resource-metadata).
