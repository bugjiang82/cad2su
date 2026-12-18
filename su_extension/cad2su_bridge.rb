# frozen_string_literal: true

require 'sketchup.rb'
require 'extensions.rb'

module CAD2SU
  EXTENSION_ID = 'cad2su_bridge'
  EXTENSION_NAME = 'CAD2SU 建模桥接 (SU 2022+)'
  EXTENSION_VERSION = '0.2.0'

  unless file_loaded?(__FILE__)
    loader = File.join(__dir__, 'cad2su_bridge', 'main.rb')
    ext = SketchupExtension.new(EXTENSION_NAME, loader)
    ext.description = '跨版本 SketchUp 2022+ JSON 任务桥接扩展，用于 CAD 图纸可控建模与模型回读核验。'
    ext.version = EXTENSION_VERSION
    ext.copyright = '2026 CAD2SU'
    ext.creator = 'CAD2SU 团队'
    Sketchup.register_extension(ext, true)
    file_loaded(__FILE__)
  end
end
