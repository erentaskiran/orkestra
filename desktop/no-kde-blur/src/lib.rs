//! gpui_platform_linux 0.3 links the real crate only for a blur of KDE that this window never uses,
//! and that code is made from an LGPL file. These types have the same Rust names, but belong to a
//! protocol of our own that no compositor announces, so gpui goes on without blur. This can go when
//! gpui no longer depends on wayland-protocols-plasma.

#[allow(dead_code, non_camel_case_types, non_upper_case_globals, unused, clippy::all)]
mod none {
    use wayland_client;
    use wayland_client::protocol::*;

    pub mod __interfaces {
        use wayland_client::protocol::__interfaces::*;
        wayland_scanner::generate_interfaces!("none.xml");
    }
    use self::__interfaces::*;
    wayland_scanner::generate_client_code!("none.xml");
}

pub mod blur {
    pub mod client {
        pub mod org_kde_kwin_blur_manager {
            pub use crate::none::ork_none_factory::OrkNoneFactory as OrgKdeKwinBlurManager;
        }
        pub mod org_kde_kwin_blur {
            pub use crate::none::ork_none_effect::OrkNoneEffect as OrgKdeKwinBlur;
        }
    }
}
