# wp-yoast-llmo-optimizer
Batch tool for WordPress Yoast SEO that generates keyword, title, meta, and image ALT via AI through the REST API to improve search and LLM parsing.

# WP Yoast + LLMO Optimizer

Python script that cooperates with Yoast SEO on WordPress and improves signals for both SEO and LLM optimization.

## Features

- Works on published posts via the WordPress REST API  
- Uses DeepSeek to generate:
  - a short, coherent SEO keyword that preserves proper nouns and dish names
  - an SEO title between 50 and 60 characters
  - a Yoast meta description up to 152 characters that ends with a sentence mark
- Ensures the keyword appears in the SEO title and the meta description
- Updates the featured image ALT text to the keyword (both `alt_text` and `_wp_attachment_image_alt`)
- Skips posts without a featured image
- Remembers processed post IDs to avoid repeats
- Interactive selector:
  - `a` processes all posts without pauses
  - `1` processes exactly one next unprocessed post
  - `100` processes in 100 post batches with confirmation between batches

## Requirements

- Python 3.9 or newer
- WordPress site with REST API
- Application Password for a user allowed to edit posts and media
- Yoast SEO installed
- Yoast meta fields need to be exposed in REST. Add this to your theme’s `functions.php` or a small mu plugin:

```php
<?php
// Expose Yoast meta to the REST API for posts, pages, and REST-enabled CPTs.
add_action('init', function () {
    $auth_cb = function( $allowed, $meta_key, $post_id, $user_id, $cap, $caps ) {
        return current_user_can('edit_post', $post_id);
    };
    $args = [
        'type'         => 'string',
        'single'       => true,
        'show_in_rest' => true,
        'auth_callback'=> $auth_cb,
    ];
    register_post_meta('post', '_yoast_wpseo_title',    $args);
    register_post_meta('post', '_yoast_wpseo_metadesc', $args);
    register_post_meta('post', '_yoast_wpseo_focuskw',  $args);

    register_post_meta('page', '_yoast_wpseo_title',    $args);
    register_post_meta('page', '_yoast_wpseo_metadesc', $args);
    register_post_meta('page', '_yoast_wpseo_focuskw',  $args);

    $custom_types = get_post_types(['show_in_rest' => true, '_builtin' => false], 'names');
    foreach ($custom_types as $pt) {
        register_post_meta($pt, '_yoast_wpseo_title',    $args);
        register_post_meta($pt, '_yoast_wpseo_metadesc', $args);
        register_post_meta($pt, '_yoast_wpseo_focuskw',  $args);
    }
});
