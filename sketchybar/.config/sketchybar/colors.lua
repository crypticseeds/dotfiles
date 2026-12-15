local colors = {}
local config_dir = os.getenv("CONFIG_DIR")
local theme_file = config_dir .. "/helpers/active_theme.txt"

-- Create the directory once when the script loads if not available yet
os.execute("mkdir -p " .. config_dir .. "/helpers")

-- 1. Define Common Colors
colors.white = 0xffffffff
colors.transparent = 0x00000000
colors.red = 0xffff4444
colors.orange = 0xffffa500
colors.green = 0xff39FF14
colors.yellow = 0xfffffc17
colors.blue = 0xff15bdf9

-- 2. Define Your Schemes
local schemes = {
	creamy = {
		bar_color = 0x70000000,
		accent_color = 0xffddc7a1,
		secondary_accent = 0xffeebb6e,
		disabled_color = 0xffa89d8c,
		background = 0xff000000,
		background_border = 0xff3c3836,
		popup_background = 0xff141414,
		popup_border = 0xff3c3836,
		black = 0xff000000,
		white = 0xffe8dfd0,
		grey = 0xffa89d8c,
		red = 0xfff0777a,
		orange = 0xffd4b896,
		green = 0xff78c77e,
		yellow = 0xffeebb6e,
		blue = 0xff92b0f4,
	},
	gruvbox = {
		bar_color = 0x70282828,
		accent_color = 0xffd79921,
		secondary_accent = 0xfffabd2f,
		disabled_color = 0xffd3d3d3,
		background = 0xfa1e1e2e,
		background_border = 0xff45475a,
		popup_background = 0xff282828,
		popup_border = 0xffd79921,
	},
	teal = {
		bar_color = 0x40001f30,
		accent_color = 0xfa001f30,
		secondary_accent = 0xff397d89,
		disabled_color = 0xff397d89,
		background = 0xff2cf9ed,
		background_border = 0xfa001f30,
		popup_background = 0xff2cf9ed,
		popup_border = 0xfa001f30,
	},
	blacknwhite = {
		bar_color = 0x40000000,
		accent_color = 0xffffffff,
		secondary_accent = 0xffa9cce3,
		disabled_color = 0xffb0b0b0,
		background = 0xfa101314,
		background_border = 0xffffffff,
		popup_background = 0xff101314,
		popup_border = 0xffffffff,
	},
	purple = {
		bar_color = 0x70140c42,
		accent_color = 0xffeb46f9,
		secondary_accent = 0xffa569bd,
		disabled_color = 0xffb8a1d9,
		background = 0xfa140c42,
		background_border = 0xff2e2a5a,
		popup_background = 0xff140c42,
		popup_border = 0xffeb46f9,
	},
	red = {
		bar_color = 0x7023090e,
		accent_color = 0xffff2453,
		secondary_accent = 0xffc0392b,
		disabled_color = 0xffe1a2a6,
		background = 0xfa23090e,
		background_border = 0xff3c1a22,
		popup_background = 0xff23090e,
		popup_border = 0xffff2453,
	},
	blue = {
		bar_color = 0x70021254,
		accent_color = 0xff15bdf9,
		secondary_accent = 0xff5dade2,
		disabled_color = 0xffaac5e0,
		background = 0xfa021254,
		background_border = 0xff223973,
		popup_background = 0xff021254,
		popup_border = 0xff15bdf9,
	},
	green = {
		bar_color = 0x70003315,
		accent_color = 0xff1dfca1,
		secondary_accent = 0xff52be80,
		disabled_color = 0xffa1e0c0,
		background = 0xfa003315,
		background_border = 0xff0f4d2b,
		popup_background = 0xff003315,
		popup_border = 0xff1dfca1,
	},
	orange = {
		bar_color = 0x70381c02,
		accent_color = 0xfff97716,
		secondary_accent = 0xffeb984e,
		disabled_color = 0xffe0bfa1,
		background = 0xfa381c02,
		background_border = 0xff4f2e11,
		popup_background = 0xff381c02,
		popup_border = 0xfff97716,
	},
	yellow = {
		bar_color = 0x702d2b02,
		accent_color = 0xfff7fc17,
		secondary_accent = 0xfff4d03f,
		disabled_color = 0xffe9dea1,
		background = 0xfa2d2b02,
		background_border = 0xff4e4b13,
		popup_background = 0xff2d2b02,
		popup_border = 0xfff7fc17,
	},
	todo = {
		bar_color = 0xff1e1e2e,
		accent_color = 0xffcad3f5,
		secondary_accent = 0xff8aadf4,
		disabled_color = 0xff939ab7,
		background = 0xff000000,
		background_border = 0x60494d64,
		popup_background = 0xff1e1e2e,
		popup_border = 0xffcad3f5,
		black = 0xff000000,
		white = 0xffcad3f5,
		red = 0xffed8796,
		green = 0xffa6da95,
		blue = 0xff8aadf4,
		yellow = 0xffeed49f,
		orange = 0xfff5a97f,
		grey = 0xff939ab7,
	},
}

-- 3. Select Active Scheme
local active_name
local first_available = next(schemes)

local f = io.open(theme_file, "r")
if f then
	local content = f:read("*all"):gsub("%s+", "")
	if schemes[content] then
		active_name = content
	end
	f:close()
end

active_name = active_name or "todo"
local active_scheme_data = schemes[active_name]

-- 4. Merge (Now simple and direct)
for k, v in pairs(active_scheme_data) do
	colors[k] = v
end

-- 5. Export Metadata
colors.active_scheme_name = active_name
colors.all_schemes = schemes

local active_hex = string.format("0x%08x", colors.accent_color)
local inactive_hex = string.format("0x%08x", colors.disabled_color)
os.execute(
	"command -v borders >/dev/null 2>&1 && borders active_color="
		.. active_hex
		.. " inactive_color="
		.. inactive_hex
		.. " width=5.0 hidpi=on &"
)

return colors
