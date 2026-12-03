<?php
/*
 * Plugin Name: Hardening
 * Description: Must-use tweaks that suppress version and user disclosure, disable the dashboard file editor, neuter XML-RPC pingback and system.multicall, and pin Jetpack Boost's concat delivery to its static cache.
 */

// Disable the dashboard theme and plugin file editors. Defined here rather than
// only in WORDPRESS_CONFIG_EXTRA so migrated wp-config.php installs get it too,
// and backed by map_meta_cap so an explicit DISALLOW_FILE_EDIT=false in a
// migrated wp-config.php cannot bypass it.
if ( ! defined( 'DISALLOW_FILE_EDIT' ) ) {
	define( 'DISALLOW_FILE_EDIT', true );
}

add_filter( 'map_meta_cap', function ( $caps, $cap ) {
	if ( in_array( $cap, [ 'edit_files', 'edit_plugins', 'edit_themes' ], true ) ) {
		return [ 'do_not_allow' ];
	}
	return $caps;
}, 10, 2 );

// Drop the <meta name="generator"> tag and RSS/Atom <generator> elements.
remove_action( 'wp_head', 'wp_generator' );
add_filter( 'the_generator', '__return_empty_string' );

// Deny anonymous user enumeration through the REST API: with no logged-in user,
// drop the users collection and single-user routes so /wp-json/wp/v2/users 404s
// instead of listing every author's login slug. wp-admin keeps them (the editor
// needs the author list) because there the request is authenticated.
add_filter( 'rest_endpoints', function ( $endpoints ) {
	if ( is_user_logged_in() ) {
		return $endpoints;
	}
	unset( $endpoints['/wp/v2/users'], $endpoints['/wp/v2/users/(?P<id>[\d]+)'] );
	return $endpoints;
} );

// Drop the users sitemap provider so /wp-sitemap.xml and
// /wp-sitemap-users-1.xml do not enumerate author slugs.
add_filter( 'wp_sitemaps_add_provider', function ( $provider, $name ) {
	if ( 'users' === $name ) {
		return false;
	}
	return $provider;
}, 10, 2 );

// Strip author fields from oEmbed discovery responses so they do not disclose
// author display names or profile URLs.
add_filter( 'oembed_response_data', function ( $data ) {
	unset( $data['author_name'], $data['author_url'] );
	return $data;
} );

// Block the ?author=N probe: anonymous author queries — and the /author/<slug>/
// archives they resolve to — redirect home before redirect_canonical can leak
// the username in the URL. Priority 0 runs this ahead of that core handler.
add_action( 'template_redirect', function () {
	if ( is_user_logged_in() ) {
		return;
	}
	if ( is_author() || isset( $_GET['author'] ) ) {
		wp_safe_redirect( home_url( '/' ) );
		exit;
	}
}, 0 );

// Strip the pingback vector while leaving XML-RPC itself enabled for Jetpack:
// drop the pingback methods and the X-Pingback header that advertises them.
add_filter( 'xmlrpc_methods', function ( $methods ) {
	unset( $methods['pingback.ping'], $methods['pingback.extensions.getPingbacks'] );
	return $methods;
} );

// Disable system.multicall to prevent XML-RPC brute-force amplification.
// IXR_Server::setCallbacks() registers system.multicall after the
// xmlrpc_methods filter runs, so unsetting it there is a no-op; subclass
// wp_xmlrpc_server via wp_xmlrpc_server_class to drop it from both callbacks
// and capabilities while leaving all other XML-RPC methods intact for Jetpack.
add_filter( 'wp_xmlrpc_server_class', function ( $class ) {
	if ( 'wp_xmlrpc_server' !== $class || ! class_exists( 'wp_xmlrpc_server', false ) ) {
		return $class;
	}
	if ( ! class_exists( 'Lex_WP_XMLRPC_Server', false ) ) {
		class Lex_WP_XMLRPC_Server extends wp_xmlrpc_server {
			public function setCapabilities() {
				parent::setCapabilities();
				unset( $this->capabilities['system.multicall'] );
			}

			public function setCallbacks() {
				parent::setCallbacks();
				unset( $this->callbacks['system.multicall'] );
			}
		}
	}
	return 'Lex_WP_XMLRPC_Server';
} );

add_filter( 'wp_headers', function ( $headers ) {
	unset( $headers['X-Pingback'] );
	return $headers;
} );

// Pin Jetpack Boost's concatenated CSS/JS to its static cache. Behind
// Cloudflare, Boost's daily loopback 404 tester never reaches the origin, so
// it records static delivery as unsupported; the tester is disabled by a
// wp-config constant, but every Boost update deletes the option that fix left
// set and bundles silently revert to PHP delivery at /_jb_static/. The filter
// outranks both the option and the tester's verdict.
add_filter( 'jetpack_boost_minify_use_static_cache_urls', '__return_true' );
