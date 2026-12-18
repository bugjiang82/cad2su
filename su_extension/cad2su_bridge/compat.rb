# frozen_string_literal: true

require 'time'

module CAD2SU
  module Compat
    MIN_SUPPORTED_MAJOR = 22
    PROTOCOL_VERSION = '1.0'

    def self.major_version
      Sketchup.version.to_i
    end

    def self.capabilities
      model = Sketchup.active_model
      {
        'protocol_version' => PROTOCOL_VERSION,
        'bridge_version' => CAD2SU::EXTENSION_VERSION,
        'su_version' => Sketchup.version,
        'su_version_number' => Sketchup.version_number,
        'su_major' => major_version,
        'supported' => major_version >= MIN_SUPPORTED_MAJOR,
        'ruby_version' => RUBY_VERSION,
        'platform' => RUBY_PLATFORM,
        'supports_tags' => model ? model.respond_to?(:layers) : true,
        'supports_layer_folders' => model && model.layers.respond_to?(:add_folder),
        'supports_persistent_id' => defined?(Sketchup::Entity) && Sketchup::Entity.method_defined?(:persistent_id),
        'supports_html_dialog' => defined?(UI::HtmlDialog) ? true : false,
        'active_model_path' => model ? model.path : '',
        'active_model_title' => model ? model.title : '',
        'updated_at' => Time.now.utc.iso8601
      }
    end

    def self.ensure_tag(model, tag_name)
      return nil if tag_name.nil? || tag_name.to_s.strip.empty?

      name = tag_name.to_s.strip
      layer = model.layers[name]
      layer ||= model.layers.add(name)
      layer
    end

    def self.assign_tag(entity, layer)
      return if layer.nil?

      entity.layer = layer
    end
  end
end
