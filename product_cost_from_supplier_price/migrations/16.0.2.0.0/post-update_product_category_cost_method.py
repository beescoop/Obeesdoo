# SPDX-FileCopyrightText: 2026 Coop IT Easy SC
#
# SPDX-License-Identifier: AGPL-3.0-or-later


def migrate(cr, version):
    cr.execute(
        """
        update ir_property as ip
        set
            fields_id = imf.id,
            name = 'property_standard_price_from_main_supplier_price',
            type = 'boolean',
            value_integer = 1,
            value_text = null
        from ir_model_fields as imf
        where
            ip.name = 'property_cost_method' and
            ip.value_text = 'standard_from_main_supplier_price' and
            ip.res_id like 'product.category,%' and
            imf.model = 'product.category' and
            imf.name = 'property_standard_price_from_main_supplier_price'
        """
    )
