-- Pull in the wezterm API
local wezterm = require 'wezterm'

-- This will hold the configuration.
local config = wezterm.config_builder()

-- This is where you actually apply your config choices.

-- For example, changing the initial geometry for new windows:
config.initial_cols = 100
config.initial_rows = 30

-- Set Default Working Directory (MEGA only exists on the Macs;
-- Linux keeps wezterm's default of $HOME)
if wezterm.target_triple:find('apple%-darwin') then
  config.default_cwd = wezterm.home_dir .. '/MEGA'
end

-- Appearance
config.font = wezterm.font 'JetBrainsMono Nerd Font'
config.font_size = 16
-- Creamy final palette (consolidated creamy cool)
config.colors = {
  foreground = '#e8dfd0',
  background = '#000000',
  cursor_bg = '#e8dfd0',
  cursor_fg = '#000000',
  cursor_border = '#e8dfd0',
  selection_bg = '#3c3836',
  selection_fg = '#e8dfd0',
  scrollbar_thumb = '#5a5048',
  split = '#3c3836',
  ansi = {
    '#040404', '#d84a33', '#5da602', '#eebb6e',
    '#417ab3', '#e5c499', '#bdcfe5', '#dbded8',
  },
  brights = {
    '#685656', '#d76b42', '#99b52c', '#ffb670',
    '#97d7ef', '#aa7900', '#bdcfe5', '#e4d5c7',
  },
  tab_bar = {
    background = '#000000',
    active_tab = { bg_color = '#141414', fg_color = '#e8dfd0' },
    inactive_tab = { bg_color = '#000000', fg_color = '#a89d8c' },
    inactive_tab_hover = { bg_color = '#1b1b1b', fg_color = '#e8dfd0' },
    new_tab = { bg_color = '#000000', fg_color = '#a89d8c' },
    new_tab_hover = { bg_color = '#1b1b1b', fg_color = '#e8dfd0' },
  },
}
config.window_decorations = 'RESIZE'
config.hide_tab_bar_if_only_one_tab = true
config.native_macos_fullscreen_mode = false
config.default_cursor_style = 'BlinkingUnderline'
config.window_close_confirmation = 'NeverPrompt'
-- config.font = wezterm.font_with_fallback({
--     'Hack Nerd Font Mono',
--     'HackNerdFontMono-Regular',
--   })

-- Key bindings
-- Make Alt/Option+Arrow move by word, matching Terminal.app/iTerm/Zed behavior.
-- Sends ESC-b / ESC-f, which zsh (emacs mode) binds to backward-word / forward-word.
config.keys = {
  { key = 'LeftArrow', mods = 'OPT', action = wezterm.action.SendString '\x1bb' },
  { key = 'RightArrow', mods = 'OPT', action = wezterm.action.SendString '\x1bf' },
  -- Uncomment to make Alt/Option+Up/Down act as plain Up/Down (history navigation)
  -- instead of printing stray A/B characters:
  -- { key = 'UpArrow', mods = 'OPT', action = wezterm.action.SendString '\x1b[A' },
  -- { key = 'DownArrow', mods = 'OPT', action = wezterm.action.SendString '\x1b[B' },
}

-- Finally, return the configuration to wezterm:
return config
