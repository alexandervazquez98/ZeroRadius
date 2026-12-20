# Oxidized model for Moxa managed switches (ZeroRadius #268).
#
# Verified against EDS-G516E firmware V6.7 over SSH: prompt "MOXA_<host>#",
# paging off with "terminal length 0", configuration from
# "show running-config". Two exports without a change are identical, so
# no volatile line needs to be removed. The login screen uses ANSI escapes.
class Moxa < Oxidized::Model
  using Refinements

  prompt /^([\w.@()-]+[#>]\s?)$/
  comment '! '

  # The login screen is drawn with ANSI escapes: the prompt follows a cursor
  # move ("ESC[3;1H") on the same line. Turn cursor moves into line breaks and
  # drop every other escape so the prompt is found.
  expect /\e\[\d*(?:;\d*)?[Hf]/ do |data, re|
    data.gsub re, "\n"
  end

  expect /\e\[[\d;?]*[A-Za-z]/ do |data, re|
    data.gsub re, ''
  end

  # Drop the echoed command and the trailing prompt.
  cmd :all do |cfg|
    cfg.cut_both
  end

  # Used when vars.remove_secret is on (ZeroRadius always sets it).
  cmd :secret do |cfg|
    cfg.gsub! /^(username \S+ password )\S+/, '\1<secret hidden>'
    cfg.gsub! /(shared-key )\S+/, '\1<secret hidden>'
    cfg.gsub! /^(snmp-server community )\S+/, '\1<secret hidden>'
    cfg.gsub! /^(snmp-server host \S+ )\S+/, '\1<secret hidden>'
    cfg.gsub! /^(snmp-server user .*?(?:auth|priv|encrypt)\S* )\S+/, '\1<secret hidden>'
    cfg
  end

  cmd 'show version' do |cfg|
    comment cfg
  end

  cmd 'show running-config' do |cfg|
    cfg.gsub! /\ABuilding configuration \.\.\.\s*\n/, ''
    cfg
  end

  cfg :telnet do
    username /^[Ll]ogin:\s?/
    password /^[Pp]assword:\s?/
  end

  cfg :telnet, :ssh do
    post_login 'terminal length 0'
    pre_logout 'exit'
  end
end
