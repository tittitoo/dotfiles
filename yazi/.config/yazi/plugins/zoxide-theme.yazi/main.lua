-- Replaces the built-in "zoxide" plugin (bound to "Z"). Same staleness
-- issue as fzf-theme.yazi: the built-in plugin's fzf colors (via
-- _ZO_FZF_OPTS) are fixed to whatever yazi's env was at launch, so a
-- light/dark switch mid-session doesn't take effect until yazi restarts.
-- This detects the theme fresh on every press instead.
--
-- Palette kept in sync by hand with `set_fzf_theme` in
-- fish/.config/fish/config.fish -- update both if either changes.

local MOCHA = table.concat({
	"--color=bg+:#313244,bg:#1E1E2E,spinner:#F5E0DC,hl:#F38BA8",
	"--color=fg:#CDD6F4,header:#F38BA8,info:#CBA6F7,pointer:#F5E0DC",
	"--color=marker:#B4BEFE,fg+:#CDD6F4,prompt:#CBA6F7,hl+:#F38BA8",
	"--color=selected-bg:#45475A",
	"--color=border:#6C7086,label:#CDD6F4",
}, " ")

local LATTE = table.concat({
	"--color=bg+:#CCD0DA,bg:#EFF1F5,spinner:#DC8A78,hl:#D20F39",
	"--color=fg:#4C4F69,header:#D20F39,info:#8839EF,pointer:#DC8A78",
	"--color=marker:#7287FD,fg+:#4C4F69,prompt:#8839EF,hl+:#D20F39",
	"--color=selected-bg:#BCC0CC",
	"--color=border:#9CA0B0,label:#4C4F69",
}, " ")

local function is_dark()
	local os_name = ya.target_os()
	if os_name == "macos" then
		local output = Command("defaults"):arg({ "read", "-g", "AppleInterfaceStyle" }):output()
		return output ~= nil and output.status.success
	elseif os_name == "linux" then
		local output = Command("gsettings"):arg({ "get", "org.gnome.desktop.interface", "color-scheme" }):output()
		return output ~= nil and output.status.success and output.stdout:lower():find("dark") ~= nil
	end
	return true
end

local cwd = ya.sync(function()
	return cx.active.current.cwd
end)

local M = {}

function M:entry()
	local _permit = ui.hide()

	-- zoxide's own `-i` reads _ZO_FZF_OPTS for its embedded fzf picker; SHELL
	-- is pinned to sh since zoxide shells out internally and fish-specific
	-- quoting/behavior isn't needed here. --layout=reverse puts the query
	-- above the results, matching fzf-theme.yazi and fish's fzf bindings
	-- (zoxide's own fzf default is the opposite: results above, query at
	-- the bottom).
	local child, err = Command("zoxide")
		:arg({ "query", "-i", "--exclude", tostring(cwd()) })
		:env(
			"_ZO_FZF_OPTS",
			'--prompt="Zoxide> " --height=80% --layout=reverse --border=rounded ' .. (is_dark() and MOCHA or LATTE)
		)
		:env("SHELL", "sh")
		:stdin(Command.INHERIT)
		:stdout(Command.PIPED)
		:spawn()

	if not child then
		return ya.notify({ title = "zoxide-theme", content = tostring(err), timeout = 5, level = "error" })
	end

	local output, err = child:wait_with_output()
	if not output then
		return ya.notify({ title = "zoxide-theme", content = tostring(err), timeout = 5, level = "error" })
	elseif not output.status.success then
		return -- cancelled (Esc/Ctrl-C) or no match
	end

	local selected = output.stdout:gsub("\n$", "")
	if selected == "" then
		return
	end

	ya.emit("cd", { Url(selected) })
end

return M
