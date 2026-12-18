# frozen_string_literal: true

module CAD2SU
  module Materials
    # Cross-version SU 2022+ material cache (Ruby 2.7 / 3.2 / 3.4 safe).
    def self.get_or_create(model, color_hex, opacity = 1.0, custom_name = nil)
      return nil if color_hex.nil? || color_hex.to_s.strip.empty?

      hex = color_hex.to_s.strip.sub(/\A#/, '').upcase
      return nil unless hex.length == 6

      alpha = [[opacity.to_f, 0.05].max, 1.0].min
      alpha_pct = (alpha * 100).round
      mat_name = if custom_name && !custom_name.to_s.strip.empty?
                   custom_name.to_s.strip
                 else
                   "CAD2SU_#{hex}_#{alpha_pct}"
                 end

      mat = model.materials[mat_name]
      return mat unless mat.nil?

      r = hex[0..1].to_i(16)
      g = hex[2..3].to_i(16)
      b = hex[4..5].to_i(16)
      mat = model.materials.add(mat_name)
      mat.color = Sketchup::Color.new(r, g, b)
      mat.alpha = alpha
      mat
    end

    def self.apply_to_entity(model, entity, color_hex, opacity = 1.0, custom_name = nil)
      mat = get_or_create(model, color_hex, opacity, custom_name)
      return nil if mat.nil?

      entity.material = mat
      mat
    end

    def self.paint_faces(entities, mat)
      return if mat.nil?

      entities.grep(Sketchup::Face).each do |f|
        f.material = mat
        f.back_material = mat
      end
    end
  end
end
