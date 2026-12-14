-- Replaces the built-in "fzf" plugin (bound to "z"). The built-in one reads
-- FZF_DEFAULT_OPTS from yazi's own process env, which is fixed at launch --
-- a light/dark switch mid-session can't change it from outside, so its
-- colors go stale until yazi restarts. This detects the theme fresh on
-- every press instead and passes it straight to the fzf child process.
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
	local dir = cwd()

	local child, err = Command("fzf")
		:arg({ "--prompt=Jump> ", "--height=80%", "--layout=reverse", "--border=rounded" })
		:env("FZF_DEFAULT_OPTS", is_dark() and MOCHA or LATTE)
		:env("FZF_DEFAULT_COMMAND", "fd -t d --follow --exclude .git --color=never")
		:cwd(tostring(dir))
		:stdin(Command.INHERIT)
		:stdout(Command.PIPED)
		:spawn()

	if not child then
		return ya.notify({ title = "fzf-theme", content = tostring(err), timeout = 5, level = "error" })
	end

	local output, err = child:wait_with_output()
	if not output then
		return ya.notify({ title = "fzf-theme", content = tostring(err), timeout = 5, level = "error" })
	elseif not output.status.success then
		return -- cancelled (Esc/Ctrl-C) or no match
	end

	local selected = output.stdout:gsub("\n$", "")
	if selected == "" then
		return
	end

	local url = dir:join(Url(selected))
	local cha = fs.cha(url)
	ya.emit(cha and cha.is_dir and "cd" or "reveal", { url })
end

return M
