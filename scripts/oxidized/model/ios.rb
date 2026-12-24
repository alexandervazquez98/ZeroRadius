# Oxidized model for Cisco IOS (ZeroRadius): the stock model, plus a login that
# accepts a banner without a line break at its end.
#
# With "banner motd ^C AUTHORIZED STAFF ONLY ^C" the switch may send the prompt
# on the line of the banner, where the stock pattern does not find it. The
# pattern stays strict after the login: a looser one could take a line of the
# configuration for the prompt and store an incomplete backup.
#
# Keep the file name: when a custom model cannot be loaded, Oxidized uses the
# stock one without a warning.
require 'oxidized/model/ios'

class IOS
  # Runs in Oxidized's SSH input.
  cfg :ssh do
    define_singleton_method(:login) do
      after_banner = /[ \t][\w.@()-]+[#>] ?\z/
      # Enter brings the prompt again, now on its own line.
      cmd '' if expect([@node.prompt, after_banner]) == after_banner
    end
  end
end
